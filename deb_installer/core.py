"""Ordinary-user DEB validation/conversion; only pacman runs via Polkit."""
from __future__ import annotations

import fcntl
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable


class BackendError(Exception):
    """A conversion or installation could not safely complete."""


class InstallCancelled(BackendError):
    """Polkit authentication was cancelled or denied."""


@dataclass(frozen=True)
class DebInfo:
    name: str
    version: str
    architecture: str
    description: str
    has_scripts: bool


@dataclass(frozen=True)
class PreparedDeb:
    path: Path
    info: DebInfo


_NAME = re.compile(r"[a-z0-9][a-z0-9+.-]+\Z")
_VERSION = re.compile(r"[0-9][A-Za-z0-9.+:~_-]*\Z")
_ARCH_NAME = re.compile(r"[a-z0-9@_+][a-z0-9@._+-]*\Z")
_ARCH_DEP = re.compile(r"[a-z0-9@_+][a-z0-9@._+-]*(?:[<>=]{1,2}[A-Za-z0-9.+:~_-]+)?\Z")
_SCRIPTS = {"preinst", "postinst", "prerm", "postrm"}
_RESERVED = _SCRIPTS | {"control", "conffiles", ".PKGINFO", ".INSTALL", ".MTREE", ".BUILDINFO", "PKGBUILD",
                        "namcap-checks", "namcap-dependencies", "namcap-libraries", "postinst_pad"}
_RELOCATION_DIRS = {"bin", "sbin", "lib", "lib32", "lib64", "usr", "usr/bin", "usr/sbin",
                    "usr/games", "usr/lib", "usr/lib32", "usr/lib64", "usr/local",
                    "usr/local/bin", "usr/local/sbin", "usr/local/games", "usr/local/lib",
                    "usr/local/lib32", "usr/local/lib64", "usr/share", "usr/share/applications"}
_TAR_SUFFIXES = ("", ".gz", ".xz", ".bz2", ".lzma", ".zst")
_REL_FIELDS = {"Depends", "Pre-Depends", "Recommends", "Suggests", "Provides", "Replaces", "Conflicts", "Breaks", "Enhances"}
_CONTROL_CASE = {name.lower(): name for name in _REL_FIELDS | {
    "Package", "Version", "Architecture", "Description", "Installed-Size",
}}
_REL_ATOM = r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?(?:\s*\((?:<<|<=|=|>=|>>)\s*[0-9][A-Za-z0-9.+:~_-]*\))?"
_RELATION = re.compile(_REL_ATOM + r"(?:\s*\|\s*" + _REL_ATOM + r")*(?:\s*,\s*" + _REL_ATOM + r"(?:\s*\|\s*" + _REL_ATOM + r")*)*\Z")
_CHROME_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){3}-[0-9]+\Z")


def _is_chrome(info: DebInfo) -> bool:
    return (info.name == "google-chrome-stable" and info.architecture == "amd64"
            and bool(_CHROME_VERSION.fullmatch(info.version)))


class _ArMember(io.RawIOBase):
    def __init__(self, source, offset: int, size: int):
        self.source = source
        self.remaining = size
        source.seek(offset)

    def read(self, size=-1):
        size = self.remaining if size < 0 else min(size, self.remaining)
        data = self.source.read(size)
        self.remaining -= len(data)
        return data

    def readable(self):
        return True


def _ar_members(source):
    if source.read(8) != b"!<arch>\n":
        raise BackendError("不是有效的 DEB（ar 文件头无效）。")
    total = os.fstat(source.fileno()).st_size
    members = {}
    while source.tell() < total:
        header = source.read(60)
        if len(header) != 60 or header[58:] != b"`\n":
            raise BackendError("DEB 的 ar 成员头损坏或被截断。")
        try:
            name = header[:16].decode("ascii").strip().removesuffix("/")
            size_text = header[48:58].decode("ascii").strip()
            if not size_text.isdigit():
                raise ValueError
            size = int(size_text)
        except ValueError as exc:
            raise BackendError("DEB 的 ar 成员名称或长度无效。") from exc
        if name in members or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            raise BackendError(f"DEB 包含重复或不支持的 ar 成员：{name!r}")
        start = source.tell()
        if start + size + size % 2 > total:
            raise BackendError("DEB 的 ar 成员数据被截断。")
        members[name] = (start, size)
        source.seek(start + size)
        if size % 2 and source.read(1) != b"\n":
            raise BackendError("DEB 的 ar 填充无效。")
    controls = [name for name in members if name in {"control.tar" + suffix for suffix in _TAR_SUFFIXES}]
    payloads = [name for name in members if name in {"data.tar" + suffix for suffix in _TAR_SUFFIXES}]
    if len(controls) != 1 or len(payloads) != 1 or "debian-binary" not in members:
        raise BackendError("DEB 必须包含唯一的 debian-binary、control.tar 和 data.tar。")
    if any(name not in {"debian-binary", controls[0], payloads[0]} and not name.startswith("_gpg") and name not in {"_kylin.crt", "_kylin.sig"} for name in members):
        raise BackendError("DEB 包含不支持的额外 ar 成员。")
    offset, size = members["debian-binary"]
    source.seek(offset)
    if size != 4 or source.read(size) != b"2.0\n":
        raise BackendError("仅支持 Debian 二进制包格式 2.0。")
    return members[controls[0]], members[payloads[0]]


def _path(name: str) -> str:
    if not name or name.startswith("/") or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise BackendError(f"归档路径无效：{name!r}")
    parts = PurePosixPath(name).parts
    if ".." in parts:
        raise BackendError(f"归档路径越界：{name!r}")
    return "/".join(parts)


def _check_tar(source, *, control=False, package=False, privileged=None):
    """Inspect without extraction; check parents after reading all entries."""
    members = {}
    contents = {}
    with tarfile.open(fileobj=source, mode="r|*") as archive:
        for member in archive:
            name = _path(member.name)
            if not name:
                if member.isdir():
                    continue
                raise BackendError("归档根目录条目类型无效。")
            if name in members:
                raise BackendError(f"归档包含重复路径：{name}")
            if not (member.isdir() or member.isfile() or member.issym() or member.islnk()):
                raise BackendError(f"不支持的归档文件类型：{name}")
            if member.mode & 0o6000:
                if (privileged is None or name != "opt/google/chrome/chrome-sandbox"
                        or member.type != tarfile.REGTYPE or member.mode != 0o4755
                        or member.uid != 0 or member.gid != 0):
                    raise BackendError(f"包请求 setuid/setgid 权限，需人工审查：{name}")
                privileged.append(name)
            root = name.split("/", 1)[0]
            if root.startswith("-"):
                raise BackendError(f"归档顶层名称不能以 - 开头：{name}")
            if control:
                if "/" in name or not member.isfile():
                    raise BackendError(f"控制归档必须是普通顶层文件：{name}")
                if name.startswith((".", "tempfile", "pkgbuildinstallations")) or name == "PKGBUILD":
                    raise BackendError(f"控制归档包含保留的 Arch 转换元数据：{name}")
            elif not package and (root in _RESERVED or root.startswith(("tempfile", "pkgbuildinstallations"))):
                raise BackendError(f"数据归档覆盖转换元数据：{name}")
            if not package and member.issym() and name in _RELOCATION_DIRS:
                raise BackendError(f"符号链接占用 debtap 需要读写的目录：{name}")
            members[name] = member
            if member.issym() and (not member.linkname or any(ord(c) < 32 for c in member.linkname)):
                raise BackendError(f"无效的符号链接：{name}")
            if control or (package and name in {".PKGINFO", ".INSTALL"}):
                if not member.isfile() or member.size > 8 * 1024 * 1024:
                    raise BackendError(f"包元数据不是普通文件或过大：{name}")
                contents[name] = archive.extractfile(member).read()
    for name, member in members.items():
        for parent in PurePosixPath(name).parents:
            ancestor = members.get(str(parent))
            if ancestor is not None and not ancestor.isdir():
                raise BackendError(f"归档路径使用非目录父项：{name}")
        if member.islnk():
            target = members.get(_path(member.linkname))
            if target is None or not target.isfile():
                raise BackendError(f"硬链接未指向归档内的普通文件：{name}")
    return contents


def _control_fields(data: bytes):
    try:
        text = data.decode("utf-8")
    except UnicodeError as exc:
        raise BackendError("DEB 控制字段不是有效 UTF-8。") from exc
    if any(ord(c) < 32 and c not in "\n\t" for c in text):
        raise BackendError("DEB 控制字段包含控制字符。")
    fields = {}
    seen = set()
    previous = None
    for line in text.splitlines():
        if not line:
            continue
        if line[0].isspace():
            if previous is None:
                raise BackendError("DEB 控制字段存在无所属字段的续行。")
            fields[previous] += ("\n" if previous == "Description" else " ") + line[1:].strip()
            continue
        match = re.fullmatch(r"([A-Za-z][A-Za-z0-9-]*):[ \t]*(.*)", line)
        if not match:
            raise BackendError("DEB 控制字段格式无效。")
        key, value = match.groups()
        folded = key.lower()
        if folded in seen:
            raise BackendError(f"DEB 包含重复控制字段：{key}")
        # debtap reads conventional case-sensitive relationship field names.
        if _CONTROL_CASE.get(folded, key) != key:
            raise BackendError(f"控制字段大小写不受 debtap 支持：{key}")
        seen.add(folded)
        fields[key] = value.strip()
        previous = key
    if not _NAME.fullmatch(fields.get("Package", "")) or not _VERSION.fullmatch(fields.get("Version", "")):
        raise BackendError("DEB 的包名或版本无效。")
    if fields.get("Architecture") not in {"amd64", "all"} or os.uname().machine != "x86_64":
        raise BackendError("本机仅支持 amd64 或 all 架构的 DEB。")
    if not fields.get("Description"):
        raise BackendError("DEB 缺少 Description 字段。")
    if not re.fullmatch(r"[0-9]+", fields.get("Installed-Size", "0")):
        raise BackendError("Installed-Size 必须是非负整数。")
    for key in _REL_FIELDS:
        if key in fields and not _RELATION.fullmatch(fields[key]):
            raise BackendError(f"{key} 包含无效或不受支持的依赖表达式。")
    return fields


def inspect_deb(path: Path) -> DebInfo:
    try:
        with Path(path).open("rb") as source:
            control_member, data_member = _ar_members(source)
            control = _check_tar(_ArMember(source, *control_member), control=True)
            if "control" not in control:
                raise BackendError("DEB 控制归档缺少 control 文件。")
            fields = _control_fields(control["control"])
            info = DebInfo(fields["Package"], fields["Version"], fields["Architecture"],
                           fields["Description"], bool(_SCRIPTS.intersection(control)))
            _check_tar(_ArMember(source, *data_member), privileged=[] if _is_chrome(info) else None)
        return info
    except (OSError, tarfile.TarError, EOFError, ValueError) as exc:
        raise BackendError(f"无法读取 DEB：{exc}") from exc


def _query(args):
    try:
        return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                              env=_environment(), check=False)
    except OSError as exc:
        raise BackendError(f"无法运行 {args[0]}：{exc}") from exc


def _environment():
    return {**os.environ, "PATH": "/usr/bin:/bin", "LC_ALL": "C", "TERM": "dumb"}


def already_installed(info: DebInfo) -> bool:
    if _is_chrome(info):
        result = _query(["/usr/bin/pacman", "-Q", "--", "google-chrome"])
        return result.returncode == 0 and result.stdout.strip() == f"google-chrome {info.version}"
    if not _NAME.fullmatch(info.name) or not _VERSION.fullmatch(info.version):
        return False
    # Be conservative for versions debtap rewrites in more complicated ways.
    if any(x in info.version for x in ("git", "svn", "cvs", "bzr", "darcs", "hg", ":", "-", "+", "~")):
        return False
    result = _query(["/usr/bin/pacman", "-Q", "--", info.name])
    return result.returncode == 0 and result.stdout.strip() == f"{info.name} {info.version}-1"


def _package_info(path: Path):
    try:
        privileged = []
        with path.open("rb") as source:
            contents = _check_tar(source, package=True, privileged=privileged)
        raw = contents.get(".PKGINFO")
        if raw is None:
            raise BackendError("转换包缺少 .PKGINFO。")
        fields = {}
        for line in raw.decode("utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.partition(" = ")
            if not separator or (not value and key != "url") or any(ord(c) < 32 for c in value):
                raise BackendError("转换包 .PKGINFO 格式无效。")
            fields.setdefault(key, []).append(value)
        for key in ("pkgname", "pkgver", "arch", "size"):
            if len(fields.get(key, [])) != 1:
                raise BackendError(f"转换包 .PKGINFO 缺少或重复字段：{key}")
        if not _ARCH_NAME.fullmatch(fields["pkgname"][0]) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+:~_-]*", fields["pkgver"][0]):
            raise BackendError("转换包的包名或版本无效。")
        if fields["arch"][0] not in {"x86_64", "any"} or not fields["size"][0].isdigit():
            raise BackendError("转换包的架构或 size 字段无效。")
        if privileged and (fields["pkgname"] != ["google-chrome"] or fields["arch"] != ["x86_64"]
                           or not _CHROME_VERSION.fullmatch(fields["pkgver"][0])):
            raise BackendError("仅 Chrome 专用适配允许保留其沙箱文件的 setuid 权限。")
        for key in ("depend", "provides", "conflict", "replaces"):
            if any(not _ARCH_DEP.fullmatch(value) for value in fields.get(key, [])):
                raise BackendError(f"转换包包含无效的 {key} 字段。")
        if ".INSTALL" in contents:
            check = subprocess.run(["/usr/bin/bash", "--noprofile", "--norc", "-n"], input=contents[".INSTALL"],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_environment(), check=False)
            if check.returncode:
                raise BackendError("转换后的 .INSTALL 语法错误；需人工适配，未删除脚本：\n" + check.stderr.decode("utf-8", "replace"))
        return fields
    except (OSError, tarfile.TarError, EOFError, ValueError) as exc:
        raise BackendError(f"转换包校验失败：{exc}") from exc


def _normalize_control(path: Path, control_member, control, fields):
    """Unfold control fields for debtap, streaming the unchanged data member."""
    previous = None
    needs_unfold = False
    for line in control["control"].decode("utf-8").splitlines():
        if line and line[0].isspace():
            needs_unfold |= previous != "Description"
        elif line:
            previous = line.partition(":")[0]
    if not needs_unfold:
        return
    control["control"] = "".join(f"{key}: {value.replace(chr(10), chr(10) + ' ')}\n" for key, value in fields.items()).encode("utf-8")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in control.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o755 if name in _SCRIPTS else 0o644
            archive.addfile(member, io.BytesIO(data))
    replacement = buffer.getvalue()
    with path.open("rb") as source:
        source.seek(8)
        output = path.with_name("normalized.deb")
        with output.open("wb") as target:
            target.write(b"!<arch>\n")
            while header := source.read(60):
                size = int(header[48:58].strip())
                start = source.tell()
                if start == control_member[0]:
                    name = "control.tar.gz/"
                    target.write(f"{name:<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(replacement):<10}`\n".encode("ascii"))
                    target.write(replacement)
                    if len(replacement) % 2:
                        target.write(b"\n")
                    source.seek(start + size + size % 2)
                else:
                    target.write(header)
                    remaining = size + size % 2
                    while remaining:
                        block = source.read(min(1024 * 1024, remaining))
                        if not block:
                            raise BackendError("复制 DEB 数据时发生截断。")
                        target.write(block)
                        remaining -= len(block)
    output.chmod(0o600)
    output.replace(path)


def _checked_replace(source, name, old, new, expected=1):
    actual = source.count(old)
    if actual != expected:
        raise BackendError(f"debtap 兼容补丁不匹配（{name}：预期 {expected} 处，实际 {actual} 处），需更新兼容适配。")
    return source.replace(old, new)


def _compatible_debtap():
    database = Path("/var/cache/debtap")
    if not all((database / name).is_file() for name in ("extended-base-packages-list", "aur-packages", "virtual-packages")) or not list(database.glob("*-packages-files")) or not list(Path("/var/cache/pkgfile").glob("*.files*")):
        raise BackendError("debtap 转换数据库缺失，需先由管理员维护数据库及当前版本兼容性，再重试。")
    source = Path("/usr/bin/debtap").read_text(encoding="utf-8")
    if "\nVersion=3.6.3\n" not in source:
        raise BackendError("本安装器的兼容转换器仅验证过 debtap 3.6.3；当前版本需更新兼容适配。")
    source = _checked_replace(source, "pkgfile 数据库匹配", "*.files?(.[[:digit:]]{3})",
                              r"\.files(\.[[:digit:]]{3})?$")
    for name, marker in (("size 起始标记", "\n# Generating size field\n"),
                         ("size 结束标记", "\n# Generating license field\n")):
        if source.count(marker) != 1:
            raise BackendError(f"debtap 兼容补丁不匹配（{name} 必须唯一），需更新兼容适配。")
    start = source.index("# Generating size field\n")
    end = source.index("# Generating license field\n")
    if start >= end:
        raise BackendError("debtap 兼容补丁不匹配（size 区块顺序），需更新兼容适配。")
    size_patch = '''# Calculate sizes by exact pathname rather than matching ls output.
package_size=$(du -sb . | cut -f1)
for metadata_file in control preinst postinst postinst_pad prerm postrm conffiles .PKGINFO pkgbuildinstallations1 pkgbuildinstallations2 pkgbuildinstallations32 pkgbuildinstallations64; do
    if [[ -f "$metadata_file" ]]; then
        package_size=$((package_size - $(stat -c %s -- "$metadata_file")))
    fi
done
echo "size = $package_size" >> .PKGINFO

'''
    source = source[:start] + size_patch + source[end:]
    # Retain required base packages instead of silently removing dependencies.
    base_guard = "\t\t\t" + r'''if [[ $(grep -q "^$(echo "$line" | gawk '{print $1}' | sed s'/-svn$\|-git$\|-cvs$\|-bzr$\|-darcs$\|-hg$//')$" /var/cache/debtap/extended-base-packages-list; echo $?) != 0 ]]; then''' + "\n"
    source = _checked_replace(source, "基础依赖保留", base_guard, "\t\t\tif true; then\n")
    for report in ("dependencies-untranslated-names-only", "optional-dependencies-untranslated-names-only-1",
                   "replacements-untranslated-names-only", "conflicts-untranslated-names-only",
                   "provisions-untranslated-names-only"):
        old = f"    echo $($(cat /tmp/debtap/{report})) | sed s'/ /, /g'\n"
        new = f"    echo $(cat /tmp/debtap/{report}) | sed s'/ /, /g'\n"
        source = _checked_replace(source, f"诊断命令 {report}", old, new)
    for indentation, expected in (("\t", 1), ("\t\t", 2), ("", 1)):
        source = _checked_replace(source, "报告保留", f"\n{indentation}rm -rf /tmp/debtap\n",
                                  f"\n{indentation}# Preserve conversion reports.\n", expected)
    source = _checked_replace(source, "报告路径", "/tmp/debtap", '\"${DEBTAP_REPORT_DIR}\"', 33)
    source = _checked_replace(
        source, "postinst case 分支",
        r'''-e '/case in "\$1"/,/configure/{/configure/!d}' -e '/case "\${1}" in/,/configure/{/,configure/!d}' ''',
        r'''-e '/case "\$1" in/,/configure/{/configure/!d}' -e '/case "\${1}" in/,/configure/{/,configure/!d}' ''')
    # Keep comment-only hooks valid without changing which hooks debtap retains.
    source = _checked_replace(source, "维护脚本空函数", "\tcat tempfile1 >> tempfile2\n",
                              "\tsed '/^[a-z_]*() {$/a\\\t:' tempfile1 >> tempfile2\n", 4)
    source = _checked_replace(source, "归档清理", "\n# Generating .MTREE file\n",
                              "\nrm -f -- namcap-checks namcap-dependencies namcap-libraries postinst_pad\n\n# Generating .MTREE file\n")
    return _checked_replace(source, "zstd 压缩", "\nzstd -q -T0 --ultra -15 *.tar\n",
                            "\nzstd -q -T2 -3 *.tar\n")


class Installer:
    def __init__(self, cache_dir: Path, emit: Callable[[str], None]):
        self.cache_dir = Path(cache_dir)
        self.emit = emit

    @contextmanager
    def prepare(self, source: Path):
        """Keep one inspected private input alive through confirmation and install."""
        if os.geteuid() == 0:
            raise BackendError("请以普通用户运行转换；仅安装阶段通过 Polkit 提权。")
        job = None
        try:
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                cache_stat = self.cache_dir.stat()
                if cache_stat.st_uid != os.getuid() or cache_stat.st_mode & 0o022:
                    raise BackendError("转换缓存目录必须由当前用户拥有，且不可由其他用户写入。")
                job = Path(tempfile.mkdtemp(prefix="job-", dir=self.cache_dir))
                self.emit(f"任务文件与诊断报告：{job}")
                snapshot = job / "input.deb"
                shutil.copyfile(Path(source), snapshot)
                snapshot.chmod(0o600)
                prepared = PreparedDeb(snapshot, inspect_deb(snapshot))
            except OSError as exc:
                raise BackendError(f"准备 DEB 失败：{exc}") from exc
            yield prepared
        finally:
            if job is not None:
                self._finish_job(job)

    def _finish_job(self, job: Path):
        """Keep small text reports; prune only directories we marked completed."""
        try:
            for entry in job.iterdir():
                if entry.name == "reports" and entry.is_dir() and not entry.is_symlink():
                    for report in entry.iterdir():
                        keep = False
                        if report.is_file() and not report.is_symlink() and report.stat().st_size <= 1024 * 1024:
                            try:
                                keep = "\0" not in report.read_text(encoding="utf-8")
                            except UnicodeError:
                                pass
                        if keep:
                            continue
                        if report.is_dir() and not report.is_symlink():
                            shutil.rmtree(report)
                        else:
                            report.unlink()
                elif entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
            (job / ".completed").touch()
            completed = [path for path in self.cache_dir.glob("job-*")
                         if path.is_dir() and not path.is_symlink() and (path / ".completed").is_file()]
            completed.sort(key=lambda path: (path / ".completed").stat().st_mtime_ns, reverse=True)
            for old_job in completed[5:]:
                shutil.rmtree(old_job)
        except OSError as exc:
            try:
                self.emit(f"任务缓存清理失败：{job}：{exc}")
            except OSError:
                pass

    def _run(self, args, *, cwd=None, privileged=False, environment=None):
        try:
            with subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                  env={**_environment(), **(environment or {})}) as process:
                for line in process.stdout:
                    self.emit(line.rstrip("\n"))
                code = process.wait()
        except OSError as exc:
            raise BackendError(f"无法运行 {args[0]}：{exc}") from exc
        if privileged and code in {126, 127}:
            raise InstallCancelled("管理员认证已取消或未获授权，未确认安装成功。")
        if code:
            raise BackendError(f"命令失败（退出码 {code}）：{Path(args[0]).name}。请查看日志；不要中断正在运行的 pacman。")

    def convert(self, prepared: PreparedDeb) -> Path:
        if os.geteuid() == 0:
            raise BackendError("请以普通用户运行转换；仅安装阶段通过 Polkit 提权。")
        try:
            with (self.cache_dir / "conversion.lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise BackendError("另一个 DEB 正在转换，请等待完成后重试。") from exc
                snapshot = prepared.path
                job = snapshot.parent
                info = prepared.info
                if _is_chrome(info):
                    from .chrome import build_chrome
                    self.emit("正在按 Arch 方式适配 Chrome，保留沙箱权限；不执行 Debian 维护脚本。")
                    package = build_chrome(prepared)
                    _package_info(package)
                    self.emit("Chrome 适配及安装包校验完成。")
                    return package
                with snapshot.open("rb") as original:
                    control_member, _ = _ar_members(original)
                    control = _check_tar(_ArMember(original, *control_member), control=True)
                fields = _control_fields(control["control"])
                for key in ("Depends", "Pre-Depends"):
                    for group in fields.get(key, "").split(","):
                        names = [re.split(r"[ :(]", alternative.strip())[0] for alternative in group.split("|")]
                        if all(name in {"dpkg", "apt", "apt-get", "aptitude", "debconf", "debconf-2.0"} for name in names):
                            raise BackendError("必需依赖要求 Debian 包管理或配置工具，需人工适配：" + group.strip())
                _normalize_control(snapshot, control_member, control, fields)
                self.emit(f"正在转换 {info.name} {info.version}…")
                script = _compatible_debtap()
                script_path = job / "debtap-compatible.sh"
                script_path.write_text(script, encoding="utf-8")
                self._run(["/usr/bin/bash", str(script_path), "-Q", "input.deb"], cwd=job,
                          environment={"DEBTAP_REPORT_DIR": str(job / "reports")})
                for report in ("dependencies-untranslated-names-only", "dependencies-missing-files"):
                    report_path = job / "reports" / report
                    if report_path.exists():
                        details = report_path.read_text(encoding="utf-8", errors="replace").strip()
                        if details:
                            raise BackendError(f"debtap 无法保留或解析必需依赖：{details}。需人工适配；诊断报告：{report_path}")
                packages = list(job.glob("*.pkg.tar.zst"))
                if len(packages) != 1:
                    raise BackendError("debtap 未生成唯一的 Arch 安装包，请查看转换日志。")
                _package_info(packages[0])
                self.emit("转换及安装包校验完成。")
                return packages[0]
        except (OSError, ValueError, tarfile.TarError) as exc:
            raise BackendError(f"转换失败：{exc}") from exc

    def install(self, package: Path) -> None:
        package = Path(package).resolve()
        _package_info(package)
        self.emit("正在检查依赖与安装事务…")
        plan = _query(["/usr/bin/pacman", "-Up", "--noconfirm", "--print-format", "%n", "--", str(package)])
        if plan.returncode:
            details = plan.stderr.strip() or plan.stdout.strip()
            raise BackendError("pacman 无法规划安装事务：" + details)
        self.emit("等待管理员认证并安装转换包…")
        self._run(["/usr/bin/pkexec", "/usr/bin/pacman", "-U", "--noconfirm", "--", str(package)], privileged=True)
        self.emit("pacman 已确认安装成功。")
