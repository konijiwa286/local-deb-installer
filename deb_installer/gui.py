"""Chinese desktop frontend for the local DEB installer."""

from contextlib import ExitStack
from datetime import datetime
from html import escape
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
import unicodedata

from . import core

TITLE = "DEB 本地安装器"


class _FrontendError(Exception):
    pass


def _printable(value):
    """Keep Unicode text while making terminal controls and bidi controls inert."""
    result = []
    for char in str(value):
        if char in "\n\t" or not unicodedata.category(char).startswith("C"):
            result.append(char)
        else:
            result.append(f"\\u{ord(char):04x}")
    return "".join(result)


def _rich(value):
    return escape(_printable(value)).replace("\n", "<br>")


def _dialog(kind, text, *extra):
    return subprocess.run(
        ["kdialog", "--title", TITLE, kind, text, *extra],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", check=False,
    )


def _notify(kind, text):
    """A missing desktop service must still leave a useful terminal diagnostic."""
    try:
        result = _dialog(kind, text)
        if result.returncode:
            print(_printable(text), file=sys.stderr)
    except OSError as exc:
        print(f"{_printable(text)}\n{_printable(exc)}", file=sys.stderr)


def _xdg_directory(variable, fallback):
    configured = os.environ.get(variable, "")
    return Path(configured) if configured and Path(configured).is_absolute() else Path.home() / fallback


def _open_log():
    directory = _xdg_directory("XDG_STATE_HOME", ".local/state") / "local-deb-installer/logs"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    stream = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix=datetime.now().strftime("%Y%m%d-%H%M%S-"),
        suffix=".log", dir=directory, delete=False,
    )
    return Path(stream.name), stream


class _Progress:
    """Own only the Zenity process; closing it never cancels backend commands."""

    def __init__(self, text):
        self.text = text
        self.process = None

    def __enter__(self):
        self.process = subprocess.Popen(
            ["zenity", "--progress", "--pulsate", "--no-cancel", "--auto-close",
             "--title", TITLE, "--text", self.text],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", start_new_session=True,
        )
        return self

    def update(self, text):
        # Callers supply fixed interface text, never backend output or filenames.
        self._write(f"#{text}\n")

    def _write(self, text):
        try:
            self.process.stdin.write(text)
            self.process.stdin.flush()
        except OSError:
            pass

    def __exit__(self, exc_type, exc, tb):
        self._write("100\n")
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


def _run_install(source, log_path, stream):
    log_error = None

    def emit(message):
        nonlocal log_error
        message = _printable(message)
        if log_error is None:
            try:
                for line in message.splitlines() or [""]:
                    stream.write(f"{datetime.now().isoformat(timespec='seconds')} {line}\n")
                stream.flush()
                return
            except OSError as exc:
                log_error = exc
                print(f"日志写入失败：{_printable(exc)}", file=sys.stderr)
        print(message, file=sys.stderr)

    def with_log(text):
        warning = f"<p>日志写入失败：{_rich(log_error)}。诊断输出已转到标准错误。</p>" if log_error else ""
        return f"<p>{text}</p><p>日志：{_rich(log_path)}</p>{warning}"

    emit(f"安装文件：{source}")
    try:
        cache_dir = _xdg_directory("XDG_CACHE_HOME", ".cache") / "local-deb-installer"
        installer = core.Installer(cache_dir=cache_dir, emit=emit)
        with ExitStack() as job:
            with _Progress("正在检查安装文件，请稍候…"):
                prepared = job.enter_context(installer.prepare(source))
                info = prepared.info
                installed = core.already_installed(info)
            package_label = f"{_rich(info.name)} {_rich(info.version)}"
            if installed:
                job.close()
                emit(f"已安装相同版本：{info.name} {info.version}")
                _notify("--msgbox", with_log(f"已安装相同版本：{package_label}"))
                return 0

            scripts = "有（安装时以管理员权限执行）" if info.has_scripts else "无"
            adaptation = ""
            if core._is_chrome(info):
                scripts = "使用 Chrome 的 Arch 专用适配，不执行 Debian 维护脚本"
                adaptation = "<p>保留 Chrome 沙箱的 setuid 权限（root:root，4755），移除 Debian 更新任务。请确认文件来自 Google 官方。</p>"
            confirmation = (
                f"<p><b>安装此 DEB 软件包？</b></p>"
                f"<p>包名：{_rich(info.name)}<br>版本：{_rich(info.version)}<br>"
                f"架构：{_rich(info.architecture)}（本机兼容）<br>安装脚本：{scripts}</p>"
                f"{adaptation}<p>{_rich(info.description)}</p><p>文件：{_rich(source)}</p>"
            )
            response = _dialog("--yesno", confirmation, "--yes-label", "安装", "--no-label", "取消")
            if response.returncode == 1:
                emit("用户已取消安装")
                return 0
            if response.returncode:
                raise _FrontendError(f"无法显示安装确认窗口：{response.stderr.strip()}")

            with _Progress("正在转换和校验软件包，请稍候…") as progress:
                package = installer.convert(prepared)
                progress.update("正在请求管理员认证并安装软件包，请完成认证…")
                installer.install(package)

        emit(f"安装成功：{info.name} {info.version}")
        _notify("--msgbox", with_log(f"安装成功：{package_label}"))
        return 0
    except core.InstallCancelled as exc:
        emit(f"安装已取消：{exc}")
        _notify("--msgbox", with_log("管理员认证已取消，安装未完成。"))
        return 0
    except (core.BackendError, _FrontendError, OSError) as exc:
        emit(f"安装失败：{exc}")
        _notify("--error", with_log(f"安装未完成：{_rich(exc)}"))
        return 1
    except Exception as exc:
        emit(traceback.format_exc())
        _notify("--error", with_log(f"安装器发生错误：{_rich(exc)}"))
        return 1


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        if os.geteuid() == 0:
            raise _FrontendError("请以普通用户启动安装器；安装时会单独请求管理员认证。")
        if len(arguments) > 1:
            raise _FrontendError("每次只能安装一个 DEB 文件。")
        if not arguments:
            selection = _dialog("--getopenfilename", str(Path.home()), "*.deb|Debian 软件包 (*.deb)")
            if selection.returncode == 1:
                return 0
            if selection.returncode:
                raise _FrontendError(f"无法选择 DEB 文件：{selection.stderr.strip()}")
            selected_path = selection.stdout.removesuffix("\n")
            if not selected_path:
                return 0
        else:
            selected_path = arguments[0]
        source = Path(selected_path).absolute()
        log_path, stream = _open_log()
    except (OSError, _FrontendError) as exc:
        _notify("--error", f"<p>{_rich(exc)}</p>")
        return 1
    try:
        return _run_install(source, log_path, stream)
    finally:
        try:
            stream.close()
        except OSError:
            pass
