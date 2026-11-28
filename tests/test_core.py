"""Behavior tests use tiny real archives; privileged processes are substituted."""
from contextlib import chdir
import io
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deb_installer import core


CONTROL = ("Package: local-deb-test\nVersion: 1.2.3\nArchitecture: amd64\n"
           "Installed-Size: 12\nDescription: Tiny fixture\n More detail\n")


def tar_bytes(entries):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content, kind in entries:
            member = tarfile.TarInfo(name)
            if kind == "dir":
                member.type = tarfile.DIRTYPE
            elif kind in ("symlink", "hardlink"):
                member.type = tarfile.SYMTYPE if kind == "symlink" else tarfile.LNKTYPE
                member.linkname = content
            else:
                member.size = len(content)
            archive.addfile(member, io.BytesIO(content) if kind == "file" else None)
    return buffer.getvalue()


def ar_bytes(members):
    result = bytearray(b"!<arch>\n")
    for name, data in members:
        result += f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(data):<10}`\n".encode()
        result += data
        if len(data) % 2:
            result += b"\n"
    return bytes(result)


def make_deb(path, control=CONTROL, data=None, extra_control=None):
    controls = [("./control", control.encode(), "file")]
    controls += extra_control or []
    members = [("debian-binary", b"2.0\n"), ("control.tar.gz", tar_bytes(controls)),
               ("data.tar.gz", tar_bytes(data if data is not None else [
                   ("./usr/share/local-deb-test/hello.txt", b"hello\n", "file")]))]
    path.write_bytes(ar_bytes(members))
    return path


def make_package(path, extra="", script=None, metadata=None):
    info = metadata or ("pkgname = local-deb-test\npkgver = 1.2.3-1\narch = x86_64\n"
                        "pkgdesc = Tiny fixture\nsize = 6\n")
    with tarfile.open(path, "w:zst") as archive:
        files = [(".PKGINFO", (info + extra).encode()),
                 ("usr/share/local-deb-test/hello.txt", b"hello\n")]
        if script is not None:
            files.append((".INSTALL", script.encode()))
        for name, content in files:
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return path


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_reads_real_deb_with_chinese_and_shell_metacharacters_in_filename(self):
        path = make_deb(self.root / "中文 空格 $(touch should-not-exist).deb")
        with chdir(self.root):
            info = core.inspect_deb(path)
        self.assertEqual((info.name, info.version, info.architecture),
                         ("local-deb-test", "1.2.3", "amd64"))
        self.assertIn("More detail", info.description)
        self.assertFalse(info.has_scripts)
        self.assertFalse((self.root / "should-not-exist").exists())

    def test_reports_scripts_without_executing_them(self):
        marker = self.root / "script-ran"
        path = make_deb(self.root / "scripts.deb", extra_control=[
            ("postinst", f"#!/bin/sh\ntouch {marker}\n".encode(), "file")])
        self.assertTrue(core.inspect_deb(path).has_scripts)
        self.assertFalse(marker.exists())

    def test_rejects_unsafe_member_paths_and_metadata_collisions(self):
        for name in ("../escape", "/tmp/escape", "usr/../../escape", "control",
                     "postinst", ".PKGINFO", ".INSTALL", "--checkpoint-action=exec=x",
                     "namcap-checks", "namcap-dependencies", "namcap-libraries", "postinst_pad"):
            with self.subTest(name=name):
                path = make_deb(self.root / "unsafe.deb", data=[(name, b"x", "file")])
                with self.assertRaises(core.BackendError):
                    core.inspect_deb(path)
        self.assertFalse((self.root.parent / "escape").exists())

    def test_rejects_symlink_parent_in_either_archive_order(self):
        for entries in ([('opt/tool/link', '/tmp', 'symlink'), ('opt/tool/link/escape', b'x', 'file')],
                        [('opt/tool/link/escape', b'x', 'file'), ('opt/tool/link', '/tmp', 'symlink')]):
            with self.subTest(entries=entries):
                path = make_deb(self.root / "links.deb", data=entries)
                with self.assertRaisesRegex(core.BackendError, '非目录父项'):
                    core.inspect_deb(path)

    def test_accepts_absolute_leaf_symlink_and_safe_relative_link(self):
        path = make_deb(self.root / "links.deb", data=[
            ('usr/bin/tool', '/opt/tool/bin/app', 'symlink'),
            ('opt/tool/lib/libx.so', 'libx.so.1', 'symlink'),
            ('opt/tool/lib/libx.so.1', b'x', 'file')])
        self.assertEqual(core.inspect_deb(path).name, 'local-deb-test')

    def test_rejects_escaping_hardlink_and_control_symlink(self):
        for data, controls in ([('usr/bin/x', '../outside', 'hardlink')], []), ([], [('postinst', '/tmp/x', 'symlink')]):
            path = make_deb(self.root / 'links.deb', data=data, extra_control=controls)
            with self.assertRaises(core.BackendError):
                core.inspect_deb(path)

    def test_rejects_invalid_identity_architecture_and_dependency_fields(self):
        invalid = [CONTROL.replace('local-deb-test', 'x;touch /tmp/no'),
                   CONTROL.replace('1.2.3', '$(touch /tmp/no)'),
                   CONTROL.replace('amd64', 'arm64'),
                   CONTROL + 'Package: duplicate\n',
                   CONTROL + 'depends: libc6\n',
                   CONTROL + 'X-Custom: first\nx-custom: duplicate\n',
                   CONTROL + 'Depends: libc6, $(touch /tmp/no)\n',
                   CONTROL.replace('Installed-Size: 12', 'Installed-Size: -1'),
                   CONTROL + 'Depends: libc6\n malicious continuation\n']
        for control in invalid:
            with self.subTest(control=control):
                with self.assertRaises(core.BackendError):
                    core.inspect_deb(make_deb(self.root / 'invalid.deb', control))

    def test_accepts_signed_deb_and_standard_folded_dependencies(self):
        path = make_deb(self.root / 'signed.deb', CONTROL + 'Depends: libc6,\n libnotify4\n')
        path.write_bytes(path.read_bytes() + ar_bytes([('_kylin.crt', b'certificate'), ('_kylin.sig', b'signature')])[8:])
        self.assertEqual(core.inspect_deb(path).name, 'local-deb-test')

    def test_normalizes_folded_dependencies_without_changing_payload(self):
        path = make_deb(self.root / 'folded.deb', CONTROL + 'Depends: bash,\n coreutils\n')
        with path.open('rb') as source:
            control_member, data_member = core._ar_members(source)
            control = core._check_tar(core._ArMember(source, *control_member), control=True)
            fields = core._control_fields(control['control'])
            source.seek(data_member[0])
            original_payload = source.read(data_member[1])
        core._normalize_control(path, control_member, control, fields)
        with path.open('rb') as source:
            control_member, data_member = core._ar_members(source)
            contents = core._check_tar(core._ArMember(source, *control_member), control=True)
            source.seek(data_member[0])
            self.assertEqual(source.read(data_member[1]), original_payload)
        self.assertIn(b'Depends: bash, coreutils\n', contents['control'])
        self.assertEqual(core.inspect_deb(path).name, 'local-deb-test')

    def test_rejects_symlinks_at_debtap_relocation_directories(self):
        outside = self.root / 'outside'
        outside.mkdir()
        marker = outside / 'keep.txt'
        marker.write_text('keep')
        for name in ('bin', 'lib', 'usr', 'usr/bin', 'usr/local', 'usr/share/applications'):
            with self.subTest(name=name):
                path = make_deb(self.root / 'escape.deb', data=[(name, str(outside), 'symlink')])
                with self.assertRaises(core.BackendError):
                    core.inspect_deb(path)
                self.assertEqual(marker.read_text(), 'keep')

    def test_rejects_mandatory_debian_package_manager_dependency(self):
        path = make_deb(self.root / 'dpkg-required.deb', CONTROL + 'Depends: dpkg (>= 1.17)\n')
        installer = core.Installer(self.root / 'cache', lambda _: None)
        with self.assertRaises(core.BackendError) as result:
            with installer.prepare(path) as prepared:
                installer.convert(prepared)
        self.assertIn('dpkg', str(result.exception))

    def test_rejects_arch_install_metadata_in_debian_control_archive(self):
        for name in ('.INSTALL', '.PKGINFO', '.MTREE', '.BUILDINFO', 'PKGBUILD', 'tempfile1'):
            with self.subTest(name=name):
                path = make_deb(self.root / 'metadata-injection.deb', extra_control=[
                    (name, b'post_install() { echo unexpected; }\n', 'file')])
                with self.assertRaises(core.BackendError):
                    core.inspect_deb(path)

    def test_rejects_duplicate_ar_payload_and_truncated_ar(self):
        path = make_deb(self.root / 'bad.deb')
        good = path.read_bytes()
        duplicate = ar_bytes([('data.tar.gz', tar_bytes([]))])[8:]
        for data in (good + duplicate, good[:-13], b'not a deb'):
            path.write_bytes(data)
            with self.assertRaises(core.BackendError):
                core.inspect_deb(path)

    def test_invalid_install_script_stops_before_authentication(self):
        package = make_package(self.root / 'bad.pkg.tar.zst', script='post_install() {\n if then\n}\n')
        installer = core.Installer(self.root / 'cache', lambda _: None)
        plan = subprocess.CompletedProcess([], 0, 'local-deb-test\n', '')
        with patch.object(core, '_query', return_value=plan), \
             patch.object(installer, '_run') as authenticate, \
             self.assertRaises(core.BackendError) as result:
            installer.install(package)
        self.assertIn('INSTALL', str(result.exception))
        authenticate.assert_not_called()

    def test_invalid_converted_metadata_is_rejected(self):
        package = make_package(self.root / 'bad.pkg.tar.zst', metadata='pkgname = bad;name\npkgver = 1-1\narch = any\nsize = 1\n')
        installer = core.Installer(self.root / 'cache', lambda _: None)
        plan = subprocess.CompletedProcess([], 0, 'local-deb-test\n', '')
        with patch.object(core, '_query', return_value=plan), \
             patch.object(installer, '_run') as authenticate, \
             self.assertRaises(core.BackendError):
            installer.install(package)
        authenticate.assert_not_called()

    def test_cancelled_authentication_and_failed_pacman_never_report_success(self):
        package = make_package(self.root / 'good.pkg.tar.zst')
        for code in (126, 127, 1):
            with self.subTest(code=code):
                messages = []
                class Process:
                    def __init__(self, *args, **kwargs): self.stdout = io.StringIO('cancelled\n')
                    def __enter__(self): return self
                    def __exit__(self, *args): return False
                    def wait(self): return code
                expected = core.InstallCancelled if code in (126, 127) else core.BackendError
                plan = subprocess.CompletedProcess([], 0, 'local-deb-test\n', '')
                with patch.object(core, '_query', return_value=plan), patch.object(core.subprocess, 'Popen', Process), self.assertRaises(expected):
                    core.Installer(self.root / 'cache', messages.append).install(package)
                self.assertFalse(any('成功' in message for message in messages))

    def test_already_installed_requires_matching_name_and_converted_version(self):
        info = core.inspect_deb(make_deb(self.root / 'good.deb'))
        for output, expected in [('local-deb-test 1.2.3-1\n', True), ('local-deb-test 1.2.2-1\n', False), ('other 1.2.3-1\n', False)]:
            with patch.object(core, '_query', return_value=subprocess.CompletedProcess([], 0, output, '')):
                self.assertEqual(core.already_installed(info), expected)

    def test_lossy_debian_revision_never_shortcuts_installation(self):
        for version in ('1.2.3-2', '1.2.3+vendor', '1.2.3~rc1', '1:1.2.3', '1.2.3.git'):
            with self.subTest(version=version):
                info = core.DebInfo('local-deb-test', version, 'amd64', 'fixture', False)
                with patch.object(core, '_query', side_effect=AssertionError('version cannot be compared; no query needed')):
                    self.assertFalse(core.already_installed(info))

    def test_unresolved_conversion_report_stops_conversion_with_details(self):
        source = make_deb(self.root / 'input.deb')
        installer = core.Installer(self.root / 'cache', lambda _: None)
        def convert(args, *, cwd, **kwargs):
            (cwd / 'reports').mkdir()
            (cwd / 'reports/dependencies-missing-files').write_text('missing-library\n')

        with installer.prepare(source) as prepared:
            with patch.object(installer, '_run', side_effect=convert), \
                 patch.object(core, '_compatible_debtap', return_value='# fixture'):
                with self.assertRaises(core.BackendError) as caught:
                    installer.convert(prepared)
            self.assertIn('missing-library', str(caught.exception))

    def test_converts_real_deb_in_private_job_and_preserves_script(self):
        path = make_deb(self.root / '中文 空格 $(touch no).deb', extra_control=[
            ('postinst', b'#!/bin/sh\ncase "$1" in\nconfigure)\necho fixture-installed\n;;\nesac\n', 'file'),
            ('prerm', b'#!/bin/sh\n# Intentionally no actions.\nexit 0\n', 'file'),
            ('postinst_pad', b'padding', 'file')])
        messages = []
        installer = core.Installer(self.root / 'cache', messages.append)
        with installer.prepare(path) as prepared:
            package = installer.convert(prepared)
            self.assertTrue(any('Extracting package data' in message for message in messages))
            self.assertTrue(package.is_file())
            self.assertTrue(package.name.endswith('.pkg.tar.zst'))
            self.assertEqual((package.parent / 'input.deb').read_bytes(), path.read_bytes())
            self.assertEqual(package.parent.stat().st_mode & 0o777, 0o700)
            with tarfile.open(package, 'r:*') as archive:
                metadata = archive.extractfile('.PKGINFO').read().decode()
                script = archive.extractfile('.INSTALL').read().decode()
                names = set(archive.getnames())
        self.assertFalse(names.intersection({'namcap-checks', 'namcap-dependencies', 'namcap-libraries', 'postinst_pad'}))
        self.assertIn('pkgname = local-deb-test', metadata)
        self.assertRegex(metadata, r'(?m)^size = [0-9]+$')
        self.assertIn('fixture-installed', script)
        self.assertFalse((self.root / 'no').exists())
        self.assertTrue((package.parent / 'reports').is_dir())
        self.assertFalse(package.exists())
        self.assertFalse((package.parent / 'input.deb').exists())

    def test_conversion_refuses_invalid_install_script(self):
        path = make_deb(self.root / 'broken-script.deb', extra_control=[
            ('postinst', b'#!/bin/sh\nif then\n', 'file')])
        installer = core.Installer(self.root / 'cache', lambda _: None)
        with self.assertRaises(core.BackendError) as result:
            with installer.prepare(path) as prepared:
                installer.convert(prepared)
        self.assertIn('INSTALL', str(result.exception))


if __name__ == '__main__':
    unittest.main()
