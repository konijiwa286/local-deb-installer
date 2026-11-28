"""Private snapshots and bounded completed-job storage, using real archives."""

from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deb_installer import core
from test_core import make_deb, make_package


class JobTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = make_deb(self.root / "安装 文件.deb")
        self.original = self.source.read_bytes()
        self.messages = []
        self.installer = core.Installer(self.root / "cache", self.messages.append)

    def test_prepare_snapshots_before_inspection_and_never_rereads_source(self):
        with self.installer.prepare(self.source) as prepared:
            job = prepared.path.parent
            self.assertNotEqual(prepared.path, self.source)
            self.assertEqual(prepared.path.read_bytes(), self.original)
            self.assertEqual(prepared.path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(job.stat().st_mode & 0o777, 0o700)
            self.source.write_bytes(b"replacement after confirmation")
            self.assertEqual(prepared.path.read_bytes(), self.original)
            self.assertEqual((prepared.info.name, prepared.info.version),
                             ("local-deb-test", "1.2.3"))

    def test_cancel_failure_and_success_remove_large_artifacts_and_preserve_text_report(self):
        for outcome in ("cancel", "failure", "success"):
            with self.subTest(outcome=outcome):
                expected = {"cancel": core.InstallCancelled, "failure": core.BackendError}.get(outcome)
                with self.assertRaises(expected) if expected else nullcontext():
                    with self.installer.prepare(self.source) as prepared:
                        job = prepared.path.parent
                        (job / "normalized.deb").write_bytes(b"partial normalization")
                        (job / "conversion-workingdir").mkdir()
                        (job / "conversion-workingdir/payload").write_bytes(b"unpacked")
                        make_package(job / "local.pkg.tar.zst")
                        reports = job / "reports"
                        reports.mkdir()
                        (reports / "dependencies-missing-files").write_text("fixture dependency\n")
                        (reports / "binary").write_bytes(b"\xff\x00\xff")
                        (reports / "huge").write_bytes(b"x" * (1024 * 1024 + 1))
                        if outcome == "cancel":
                            raise core.InstallCancelled("cancelled")
                        if outcome == "failure":
                            raise core.BackendError("conversion failed")
                self.assertFalse((job / "input.deb").exists())
                self.assertFalse((job / "normalized.deb").exists())
                self.assertFalse((job / "conversion-workingdir").exists())
                self.assertFalse((job / "local.pkg.tar.zst").exists())
                self.assertEqual((reports / "dependencies-missing-files").read_text(), "fixture dependency\n")
                self.assertFalse((reports / "binary").exists())
                self.assertFalse((reports / "huge").exists())
                self.assertEqual(self.source.read_bytes(), self.original)

    def test_invalid_input_is_cleaned_even_when_preparation_fails(self):
        self.source.write_bytes(b"not a DEB")
        with self.assertRaises(core.BackendError):
            with self.installer.prepare(self.source):
                self.fail("invalid input reached confirmation")
        self.assertEqual(self.source.read_bytes(), b"not a DEB")
        self.assertFalse(list(self.installer.cache_dir.glob("job-*/input.deb")))

    def test_only_last_five_completed_jobs_are_retained_and_active_jobs_survive(self):
        completed = []
        with self.installer.prepare(self.source) as active:
            legacy = self.installer.cache_dir / "job-legacy-unmarked"
            legacy.mkdir()
            (legacy / "keep.deb").write_bytes(b"unmarked existing job")
            for _ in range(8):
                with self.installer.prepare(self.source) as prepared:
                    completed.append(prepared.path.parent)
            self.assertTrue(active.path.is_file())
            self.assertEqual([job.exists() for job in completed], [False] * 3 + [True] * 5)
            self.assertTrue((legacy / "keep.deb").is_file())
        self.assertEqual(len([job for job in completed if job.exists()]), 4)
        self.assertTrue(legacy.is_dir())

    def test_cleanup_error_does_not_replace_conversion_result_or_original_failure(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                with patch.object(core.shutil, "rmtree", side_effect=OSError("cleanup denied")):
                    expected = self.assertRaisesRegex(core.BackendError, "original conversion failure") if fail else nullcontext()
                    with expected:
                        with self.installer.prepare(self.source) as prepared:
                            (prepared.path.parent / "workingdir").mkdir()
                            if fail:
                                raise core.BackendError("original conversion failure")
                self.assertTrue(any("清理" in message for message in self.messages))

    def test_conversion_reuses_snapshot_without_a_second_payload_validation(self):
        def convert_process(args, *, cwd=None, **kwargs):
            self.assertEqual((cwd / "input.deb").read_bytes(), self.original)
            make_package(cwd / "local.pkg.tar.zst")

        with patch.object(core, "_check_tar", wraps=core._check_tar) as checks:
            with self.installer.prepare(self.source) as prepared:
                self.source.write_bytes(b"original filename was replaced")
                with patch.object(core, "_compatible_debtap", return_value="# fixture converter\n"), \
                     patch.object(self.installer, "_run", side_effect=convert_process):
                    package = self.installer.convert(prepared)
                    self.assertEqual(core._package_info(package)["pkgname"], ["local-deb-test"])
            payload_scans = [call for call in checks.call_args_list
                             if not call.kwargs.get("control") and not call.kwargs.get("package")]
            self.assertEqual(len(payload_scans), 1)


if __name__ == "__main__":
    unittest.main()
