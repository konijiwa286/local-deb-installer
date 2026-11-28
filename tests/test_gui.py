"""Exercise desktop flows with only the backend and desktop boundary replaced."""

from contextlib import contextmanager
import io
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from dataclasses import replace
from unittest.mock import patch

from deb_installer import gui
from deb_installer import core as real_core
from deb_installer.core import BackendError, InstallCancelled
from test_core import CONTROL, make_deb


class ProgressPipe(io.StringIO):
    def __init__(self, broken=False):
        super().__init__()
        self.broken = broken

    def write(self, value):
        if self.broken:
            raise BrokenPipeError("progress window closed")
        return super().write(value)


class Desktop:
    """KDialog results and a Zenity process, with no real display required."""

    def __init__(self):
        self.calls = []
        self.confirm_code = 0
        self.choose_code = 0
        self.selection = ""
        self.closed_progress = False
        self.active_progress = False
        self.confirm_while_busy = False

    def run(self, args, **kwargs):
        if not isinstance(args, list) or kwargs.get("shell"):
            raise AssertionError("desktop commands must use argument arrays")
        if args[0] != "kdialog":
            raise AssertionError(f"unexpected desktop command: {args!r}")
        self.calls.append(args)
        if "--getopenfilename" in args:
            return subprocess.CompletedProcess(args, self.choose_code, self.selection, "")
        if "--yesno" in args:
            self.confirm_while_busy = self.active_progress
            return subprocess.CompletedProcess(args, self.confirm_code, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    def popen(self, args, **kwargs):
        if not isinstance(args, list) or args[0] != "zenity" or kwargs.get("shell"):
            raise AssertionError(f"unexpected progress command: {args!r}")
        self.calls.append(args)
        self.active_progress = True

        def wait(timeout=None):
            self.active_progress = False
            return 0

        return SimpleNamespace(
            stdin=ProgressPipe(self.closed_progress),
            wait=wait,
            terminate=lambda: None,
        )

    def messages(self, kind):
        return [args[args.index(kind) + 1] for args in self.calls if kind in args]


class GuiFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base / "安装 文件 <&>.deb"
        self.source.write_bytes(b"DEB input owned by the backend")
        self.desktop = Desktop()
        self.info = real_core.DebInfo(
            name="demo", version="1.2-3", architecture="amd64",
            description="中文软件包 <script>内容</script>",
            has_scripts=True,
        )
        self.convert_error = None
        self.inspect_error = None
        self.install_error = None
        self.installed = False
        self.input_seen = None
        self.inspection_with_progress = False
        self.preparation_active = False
        self.prepared = None
        test = self

        class Installer:
            def __init__(self, cache_dir, emit):
                self.cache_dir = cache_dir
                self.emit = emit

            @contextmanager
            def prepare(self, path):
                test.preparation_active = True
                test.input_seen = path
                try:
                    test.inspection_with_progress = test.desktop.active_progress
                    if test.inspect_error:
                        raise test.inspect_error
                    test.prepared = real_core.PreparedDeb(self.cache_dir / "private/input.deb", test.info)
                    yield test.prepared
                finally:
                    test.preparation_active = False

            def convert(self, prepared):
                if prepared is not test.prepared or not test.preparation_active:
                    raise AssertionError("conversion must use the active prepared input")
                self.emit("转换输出：中文\n\x1b[31m不可执行的日志文本")
                if test.convert_error:
                    raise test.convert_error
                return self.cache_dir / "demo.pkg.tar.zst"

            def install(self, package):
                if not test.preparation_active:
                    raise AssertionError("snapshot must remain active through installation")
                if test.install_error:
                    raise test.install_error
                self.emit("pacman 已确认安装完成")

        self.enterContext(patch.dict(os.environ, {
            "XDG_CACHE_HOME": str(self.base / "cache"),
            "XDG_STATE_HOME": str(self.base / "state"),
        }))
        self.enterContext(patch.object(real_core, "Installer", Installer))
        self.enterContext(patch.object(real_core, "already_installed", lambda info: self.installed))
        self.enterContext(patch("os.geteuid", return_value=1000))
        self.enterContext(patch("subprocess.run", side_effect=self.desktop.run))
        self.enterContext(patch("subprocess.Popen", side_effect=self.desktop.popen))

    def log_text(self):
        logs = list((self.base / "state/local-deb-installer/logs").glob("*.log"))
        self.assertEqual(len(logs), 1, "each attempted install needs one persistent log")
        self.assertEqual(logs[0].stat().st_mode & 0o777, 0o600)
        return logs[0], logs[0].read_text(encoding="utf-8")

    def message(self, kind):
        messages = self.desktop.messages(kind)
        self.assertTrue(messages, f"expected a visible {kind} dialog")
        return messages[-1]

    def test_file_chooser_install_shows_escaped_metadata_and_completion_log(self):
        self.desktop.selection = str(self.source) + "\n"
        self.assertEqual(gui.main([]), 0)
        confirmation = self.message("--yesno")
        self.assertIn("demo", confirmation)
        self.assertIn("安装 文件 &lt;&amp;&gt;.deb", confirmation)
        self.assertIn("1.2-3", confirmation)
        self.assertIn("amd64", confirmation)
        self.assertIn("安装脚本", confirmation)
        self.assertIn("&lt;script&gt;", confirmation)
        self.assertNotIn("<script>", confirmation)
        self.assertEqual(self.input_seen, self.source)
        self.assertTrue(self.inspection_with_progress)
        self.assertFalse(self.desktop.confirm_while_busy)
        self.assertFalse(self.desktop.active_progress)
        self.assertFalse(self.preparation_active)
        log_path, content = self.log_text()
        self.assertIn("pacman 已确认安装完成", content)
        self.assertNotIn("\x1b", content)
        self.assertIn(str(log_path), self.message("--msgbox"))
        self.assertIn("安装成功", self.message("--msgbox"))

    def test_failed_conversion_returns_failure_and_points_to_diagnostic_log(self):
        self.convert_error = BackendError("安装脚本语法错误：postinst")
        self.assertEqual(gui.main([str(self.source)]), 1)
        log_path, content = self.log_text()
        self.assertIn("安装脚本语法错误：postinst", content)
        visible = self.message("--error")
        self.assertIn("安装脚本语法错误：postinst", visible)
        self.assertIn(str(log_path), visible)
        self.assertFalse(self.desktop.messages("--msgbox"))
        self.assertFalse(self.desktop.active_progress)

    def test_log_failure_preserves_install_result_and_shows_warning(self):
        for operation, install_failed in (("write", False), ("flush", False), ("write", True), ("flush", True)):
            with self.subTest(operation=operation, install_failed=install_failed):
                self.desktop.calls.clear()
                self.install_error = BackendError("pacman failed") if install_failed else None
                failed = io.StringIO()
                self.addCleanup(failed.close)
                with patch.object(failed, operation, side_effect=OSError("disk full")), \
                     patch.object(failed, "close", side_effect=OSError("disk full")), \
                     patch.object(gui, "_open_log", return_value=(self.base / "failed.log", failed)), \
                     patch.object(gui.sys, "stderr", io.StringIO()) as stderr:
                    self.assertEqual(gui.main([str(self.source)]), int(install_failed))
                self.assertIn("disk full", stderr.getvalue())
                message = self.message("--error" if install_failed else "--msgbox")
                self.assertIn("pacman failed" if install_failed else "安装成功", message)
                self.assertIn("日志写入失败", message)
                self.assertFalse(self.desktop.messages("--msgbox" if install_failed else "--error"))

    def test_chrome_confirmation_explains_sandbox_permissions_and_native_adaptation(self):
        self.info = replace(self.info, name="google-chrome-stable", version="156.0.8078.79-1")
        self.desktop.confirm_code = 1
        self.assertEqual(gui.main([str(self.source)]), 0)
        confirmation = self.message("--yesno")
        self.assertIn("4755", confirmation)
        self.assertIn("不执行 Debian 维护脚本", confirmation)
        self.assertIn("Google 官方", confirmation)
        self.assertNotIn("以管理员权限执行", confirmation)
        self.assertNotIn("转换输出", self.log_text()[1])

    def test_unmatched_chrome_identity_keeps_generic_script_warning(self):
        self.desktop.confirm_code = 1
        for version, architecture in (("156.0.8078.79-1", "all"), ("1.2", "amd64")):
            with self.subTest(version=version, architecture=architecture):
                self.desktop.calls.clear()
                self.info = replace(self.info, name="google-chrome-stable", version=version,
                                    architecture=architecture)
                self.assertEqual(gui.main([str(self.source)]), 0)
                self.assertIn("以管理员权限执行", self.message("--yesno"))
                self.assertNotIn("不执行 Debian 维护脚本", self.message("--yesno"))

    def test_invalid_archive_stops_inspection_progress_and_saves_error(self):
        self.inspect_error = BackendError("DEB 文件无效或已损坏")
        self.assertEqual(gui.main([str(self.source)]), 1)
        self.assertTrue(self.inspection_with_progress)
        self.assertFalse(self.desktop.active_progress)
        self.assertIn("DEB 文件无效或已损坏", self.message("--error"))
        self.assertIn("DEB 文件无效或已损坏", self.log_text()[1])
        self.assertFalse(self.desktop.messages("--yesno"))

    def test_failed_pacman_never_reports_success(self):
        self.install_error = BackendError("pacman 安装失败，返回码 1")
        self.assertEqual(gui.main([str(self.source)]), 1)
        self.assertIn("pacman 安装失败", self.message("--error"))
        self.assertFalse(self.desktop.messages("--msgbox"))
        self.assertNotIn("安装成功", self.log_text()[1])

    def test_authentication_cancel_is_neutral_and_never_reports_success(self):
        self.install_error = InstallCancelled("管理员认证已取消")
        self.assertEqual(gui.main([str(self.source)]), 0)
        visible = self.message("--msgbox")
        self.assertIn("取消", visible)
        self.assertNotIn("成功", visible)
        self.assertIn(str(self.log_text()[0]), visible)
        self.assertFalse(self.desktop.messages("--error"))

    def test_exact_installed_version_exits_before_confirmation_or_conversion(self):
        self.installed = True
        self.convert_error = AssertionError("installed package must not be converted")
        notify = gui._notify

        def notify_after_cleanup(kind, text):
            self.assertFalse(self.preparation_active, 'release input before the blocking result dialog')
            return notify(kind, text)

        with patch.object(gui, '_notify', side_effect=notify_after_cleanup):
            self.assertEqual(gui.main([str(self.source)]), 0)
        self.assertIn("已安装", self.message("--msgbox"))
        self.assertIn("1.2-3", self.message("--msgbox"))
        self.assertFalse(self.desktop.messages("--yesno"))
        self.assertIn("已安装", self.log_text()[1])

    def test_user_declining_confirmation_does_not_start_install(self):
        self.desktop.confirm_code = 1
        self.convert_error = AssertionError("declined install must not convert")
        self.assertEqual(gui.main([str(self.source)]), 0)
        self.assertIn("取消", self.log_text()[1])
        self.assertFalse(self.desktop.messages("--msgbox"))
        self.assertFalse(self.desktop.messages("--error"))

    def test_cancelled_file_chooser_has_no_install_or_error(self):
        self.desktop.choose_code = 1
        self.assertEqual(gui.main([]), 0)
        self.assertTrue(self.desktop.messages("--getopenfilename"))
        self.assertFalse(self.desktop.messages("--yesno"))
        self.assertFalse(self.desktop.messages("--error"))

    def test_closing_progress_window_does_not_interrupt_install(self):
        self.desktop.closed_progress = True
        self.assertEqual(gui.main([str(self.source)]), 0)
        self.assertIn("安装成功", self.message("--msgbox"))
        self.assertIn("pacman 已确认安装完成", self.log_text()[1])

    def test_root_frontend_is_rejected_before_install(self):
        with patch("os.geteuid", return_value=0):
            self.assertEqual(gui.main([str(self.source)]), 1)
        self.assertIn("普通用户", self.message("--error"))
        self.assertFalse(self.desktop.messages("--yesno"))


class GuiIntegrationTests(unittest.TestCase):
    def test_replacing_real_deb_during_confirmation_preserves_converted_input_and_labels(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = base / "安装 文件 <&>.deb"
        original = make_deb(source).read_bytes()
        labels = []
        installed = []

        class Progress:
            def __init__(self, text): pass
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def update(self, text): pass

        def confirm(kind, text, *extra):
            self.assertEqual(kind, "--yesno")
            labels.append(text)
            replacement = CONTROL.replace("local-deb-test", "replaced-package").replace("1.2.3", "9.9.9")
            make_deb(source, replacement, data=[("usr/share/replaced", b"replacement", "file")])
            return subprocess.CompletedProcess([], 0, "", "")

        def install(installer, package):
            installed.append(real_core._package_info(package))
            self.assertEqual((package.parent / "input.deb").read_bytes(), original)
            self.assertTrue(package.is_file())

        # Keep real inspection/conversion; replace only desktop and administrator boundaries.
        with patch.dict(os.environ, {
                 "XDG_CACHE_HOME": str(base / "cache"),
                 "XDG_STATE_HOME": str(base / "state"),
             }), \
             patch.object(gui, "_Progress", Progress), \
             patch.object(gui, "_dialog", side_effect=confirm), \
             patch.object(gui, "_notify", side_effect=lambda kind, text: labels.append(text)), \
             patch.object(real_core, "already_installed", return_value=False), \
             patch.object(real_core.Installer, "install", new=install):
            self.assertEqual(gui.main([str(source)]), 0)
        self.assertEqual(installed[0]["pkgname"], ["local-deb-test"])
        self.assertEqual(installed[0]["pkgver"], ["1.2.3-1"])
        self.assertTrue(all("local-deb-test" in label and "1.2.3" in label for label in labels))
        self.assertTrue(all("replaced-package" not in label for label in labels))
        self.assertFalse(list((base / "cache").glob("**/*.deb")))
        self.assertFalse(list((base / "cache").glob("**/*.pkg.tar.zst")))


if __name__ == "__main__":
    unittest.main()
