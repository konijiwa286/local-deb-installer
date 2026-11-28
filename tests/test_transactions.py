"""Native pacman owns dependency resolution and the one privileged transaction."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deb_installer import core
from test_core import make_package


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.package = make_package(self.root / '本地 软件.pkg.tar.zst', extra='depend = cowsay\n')

    def test_repo_dependencies_and_local_package_use_one_privileged_transaction(self):
        queries, commands, messages = [], [], []

        def query(args):
            queries.append(args)
            return subprocess.CompletedProcess(args, 0, 'cowsay\nlocal-deb-test\n', '')

        def execute(args, **kwargs):
            commands.append((args, kwargs))

        installer = core.Installer(self.root / 'cache', messages.append)
        with patch.object(core, '_query', side_effect=query), patch.object(installer, '_run', side_effect=execute):
            installer.install(self.package)

        self.assertEqual(queries, [[
            '/usr/bin/pacman', '-Up', '--noconfirm', '--print-format', '%n', '--', str(self.package),
        ]])
        self.assertEqual(commands, [([
            '/usr/bin/pkexec', '/usr/bin/pacman', '-U', '--noconfirm', '--', str(self.package),
        ], {'privileged': True})])
        self.assertIn('成功', messages[-1])

    def test_unresolvable_plan_preserves_native_error_and_never_authenticates(self):
        installer = core.Installer(self.root / 'cache', lambda _: None)
        for error in ('error: unable to satisfy dependency aur-only-library',
                      "error: database 'openai-chatgpt' is not valid (invalid or corrupted database (PGP signature))"):
            with self.subTest(error=error):
                result = subprocess.CompletedProcess([], 1, '', error)
                with patch.object(core, '_query', return_value=result), \
                     patch.object(installer, '_run', side_effect=AssertionError('must not authenticate')):
                    with self.assertRaises(core.BackendError) as caught:
                        installer.install(self.package)
                self.assertIn(error, str(caught.exception))


if __name__ == '__main__':
    unittest.main()
