"""Reject debtap source drift before returning a partially patched converter."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deb_installer import core


class CompatibilityPatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = Path("/usr/bin/debtap").read_text(encoding="utf-8")

    def assert_rejected(self, source, patch_name):
        with patch.object(Path, "read_text", return_value=source):
            with self.assertRaises(core.BackendError) as result:
                core._compatible_debtap()
        self.assertIn(patch_name, str(result.exception))

    def test_rejects_changed_required_patch_targets(self):
        # These are valid source edits that previously left some patches unapplied.
        changes = [
            ("*.files?(.[[:digit:]]{3})", "*.files?(.[[:digit:]]{2})", "pkgfile"),
            ("# Generating size field\n", "# Generating package size field\n", "size 起始"),
            ("# Generating license field\n", "# Generating package license field\n", "size 结束"),
            ("extended-base-packages-list; echo $?) != 0 ]]; then",
             "extended-base-packages-list; echo $?) !=  0 ]]; then", "基础依赖"),
            ("\trm -rf /tmp/debtap\n", "\trm -rf -- /tmp/debtap\n", "报告保留"),
            ("mv *untranslated* /tmp/debtap", "mv *untranslated* /tmp/new-debtap", "报告路径"),
            (r'''-e '/case in "\$1"/,/configure/{/configure/!d}' -e '/case "\${1}" in/''',
             r'''-e '/case in "\$1"/,/configure/{/configure/!d}'  -e '/case "\${1}" in/''', "postinst case"),
            ("\tcat tempfile1 >> tempfile2\n", "\tcat -- tempfile1 >> tempfile2\n", "维护脚本空函数"),
            ("# Generating .MTREE file\n", "# Generating package .MTREE file\n", "归档清理"),
            ("zstd -q -T0 --ultra -15", "zstd -q -T0 --ultra -14", "zstd"),
        ]
        for old, new, patch_name in changes:
            with self.subTest(patch=patch_name):
                self.assert_rejected(self.source.replace(old, new, 1), patch_name)

    def test_rejects_changed_diagnostic_command_for_each_report(self):
        for report in ("dependencies-untranslated-names-only",
                       "optional-dependencies-untranslated-names-only-1",
                       "replacements-untranslated-names-only",
                       "conflicts-untranslated-names-only",
                       "provisions-untranslated-names-only"):
            with self.subTest(report=report):
                old = f"echo $($(cat /tmp/debtap/{report}))"
                new = f"echo  $($(cat /tmp/debtap/{report}))"
                self.assert_rejected(self.source.replace(old, new, 1), "诊断命令")

    def test_rejects_duplicated_patch_targets(self):
        targets = [
            ("*.files?(.[[:digit:]]{3})", "pkgfile"),
            ("# Generating size field", "size 起始"),
            ("# Generating license field", "size 结束"),
            ("# Generating .MTREE file", "归档清理"),
            ("zstd -q -T0 --ultra -15 *.tar", "zstd"),
        ]
        for target, patch_name in targets:
            with self.subTest(patch=patch_name):
                self.assert_rejected(self.source + "\n" + target + "\n", patch_name)

    def test_rejects_reversed_size_block_anchors(self):
        changed = self.source.replace("# Generating size field", "# Temporary marker")
        changed = changed.replace("# Generating license field", "# Generating size field")
        changed = changed.replace("# Temporary marker", "# Generating license field")
        self.assert_rejected(changed, "size 区块顺序")

    def test_installed_debtap_generates_valid_bash(self):
        result = subprocess.run(["/usr/bin/bash", "-n"], input=core._compatible_debtap(),
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def generate_install(self, scripts):
        source = core._compatible_debtap()
        start = source.index('\n# Generating .INSTALL file (if necessary)\n')
        end = source.index('\n# Prompting user for editing .PKGINFO and .INSTALL files\n', start)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.PKGINFO').write_text('pkgname = fixture\npkgver = 1-1\narch = x86_64\n')
            (root / 'control').write_text('Architecture: amd64\n')
            for name, text in scripts.items():
                (root / name).write_text(text)
            result = subprocess.run(['/usr/bin/bash', '--noprofile', '--norc'],
                                    input=source[start:end], cwd=root, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return (root / '.INSTALL').read_text()

    def test_quoted_postinst_case_runs_configure_body_for_install_and_upgrade(self):
        script = self.generate_install({'postinst': (
            '#!/bin/sh\ncase "$1" in\n'
            'configure)\n printf "%s\\n" configured\n ;;\n'
            'abort-upgrade|abort-remove|abort-deconfigure)\n ;;\nesac\nexit 0\n'
        )})
        syntax = subprocess.run(['/usr/bin/bash', '-n'], input=script, text=True, capture_output=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        result = subprocess.run(['/usr/bin/bash', '--noprofile', '--norc'],
                                input=script + '\npost_install\npost_upgrade\n',
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'configured\nconfigured\n')

    def test_comment_only_maintenance_hooks_remain_valid_noops(self):
        for name, hook in (('preinst', 'pre_install'), ('postinst', 'post_install'),
                           ('prerm', 'pre_remove'), ('postrm', 'post_remove')):
            with self.subTest(script=name):
                script = self.generate_install({name: '#!/bin/sh\n# Intentionally no work.\nexit 0\n'})
                syntax = subprocess.run(['/usr/bin/bash', '-n'], input=script, text=True, capture_output=True)
                self.assertEqual(syntax.returncode, 0, syntax.stderr)
                result = subprocess.run(['/usr/bin/bash', '--noprofile', '--norc'],
                                        input=script + f'\n{hook}\n', text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, '')


if __name__ == "__main__":
    unittest.main()
