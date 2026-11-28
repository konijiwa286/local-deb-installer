"""Repackage a validated stable Chrome payload using Arch dependencies.

Recipe reference: https://aur.archlinux.org/cgit/aur.git/plain/PKGBUILD?h=google-chrome
Never execute Debian maintenance scripts or their apt update jobs.
"""
import io
import re
import tarfile

from .core import BackendError, PreparedDeb, _ar_members, _ArMember, _path


def build_chrome(prepared: PreparedDeb):
    output = prepared.path.parent / f"google-chrome-{prepared.info.version}-x86_64.pkg.tar.zst"
    required = {"opt/google/chrome/chrome", "opt/google/chrome/chrome-sandbox",
                "opt/google/chrome/google-chrome", "usr/bin/google-chrome-stable",
                "usr/share/applications/google-chrome.desktop"}
    size = 0
    with prepared.path.open("rb") as source, tarfile.open(output, "w:zst", level=3) as target:
        _, data = _ar_members(source)
        with tarfile.open(fileobj=_ArMember(source, *data), mode="r|*") as archive:
            for member in archive:
                name = _path(member.name)
                if (name in {"", "etc", "etc/cron.daily", "opt/google/chrome/cron"}
                        or name.startswith(("etc/cron.daily/", "opt/google/chrome/cron/"))):
                    continue
                if name in required:
                    if name == "usr/bin/google-chrome-stable":
                        if not member.issym() or member.linkname != "/opt/google/chrome/google-chrome":
                            raise BackendError("Chrome 启动器链接不符合已验证布局。")
                    elif not member.isfile():
                        raise BackendError(f"Chrome 必需文件不是普通文件：{name}")
                    required.remove(name)
                member.name = name
                member.uid = member.gid = 0
                member.uname = member.gname = "root"
                stream = archive.extractfile(member) if member.isfile() else None
                icon = re.fullmatch(r"opt/google/chrome/product_logo_(16|24|32|48|64|128|256)\.png", name)
                if icon or name == "opt/google/chrome/WidevineCdm/LICENSE":
                    if not member.isfile() or member.size > 8 * 1024 * 1024:
                        raise BackendError(f"Chrome 图标或许可证文件无效：{name}")
                    if icon:
                        pixels = icon[1]
                        member.name = f"usr/share/icons/hicolor/{pixels}x{pixels}/apps/google-chrome.png"
                        member.mode = 0o644
                    else:
                        content = stream.read()
                        target.addfile(member, io.BytesIO(content))
                        size += member.size
                        member.name = "usr/share/licenses/google-chrome/Widevine-LICENSE.txt"
                        stream = io.BytesIO(content)
                target.addfile(member, stream)
                size += member.size
        if required:
            raise BackendError("Chrome 安装包布局不受支持，缺少：" + ", ".join(sorted(required)))
        launcher = tarfile.TarInfo("usr/bin/google-chrome")
        launcher.type = tarfile.SYMTYPE
        launcher.linkname = "google-chrome-stable"
        launcher.mode = 0o777
        target.addfile(launcher)
        dependencies = ("alsa-lib", "gtk3", "libcups", "libxss", "libxtst", "nss", "ttf-liberation", "xdg-utils")
        metadata = (f"pkgname = google-chrome\npkgver = {prepared.info.version}\narch = x86_64\n"
                    f"pkgdesc = The web browser from Google\nsize = {size}\n"
                    "url = https://www.google.com/chrome\nlicense = custom:chrome\n"
                    "provides = www-browser\n"
                    f"provides = google-chrome-stable={prepared.info.version}\n"
                    "conflict = google-chrome-stable\n"
                    + "".join(f"depend = {dependency}\n" for dependency in dependencies)).encode()
        member = tarfile.TarInfo(".PKGINFO")
        member.size = len(metadata)
        member.mode = 0o644
        target.addfile(member, io.BytesIO(metadata))
    return output
