"""Chrome DEBs require an Arch recipe, not Debian maintenance scripts."""
import io
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from deb_installer import core
from test_core import ar_bytes, tar_bytes


CONTROL = ("Package: google-chrome-stable\nVersion: 156.0.8078.79-1\n"
           "Architecture: amd64\nDescription: Google Chrome\n"
           "Pre-Depends: dpkg (>= 1.14.0)\nDepends: libc6, fonts-liberation\n")


def chrome_deb(path, control=CONTROL, mode=0o4755, uid=0, sandbox_type=tarfile.REGTYPE):
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w:gz") as archive:
        for name, content in (
            ("opt/google/chrome/chrome", b"chrome executable"),
            ("opt/google/chrome/chrome-sandbox", b"sandbox executable"),
            ("opt/google/chrome/google-chrome", b"#!/bin/sh\nexec /opt/google/chrome/chrome\n"),
            ("usr/share/applications/google-chrome.desktop", b"[Desktop Entry]\nExec=/usr/bin/google-chrome-stable %U\n"),
            ("opt/google/chrome/product_logo_48.png", b"icon"),
            ("opt/google/chrome/cron/google-chrome", b"Debian update job"),
            ("etc/cron.daily-settings", b"keep this configuration"),
            ("opt/google/chrome/cron-settings", b"keep this too"),
            ("opt/google/chrome/WidevineCdm/LICENSE", b"Widevine license"),
        ):
            member = tarfile.TarInfo(name)
            member.size = len(content)
            member.mode = 0o755
            if name.endswith("chrome-sandbox"):
                member.mode, member.uid, member.type = mode, uid, sandbox_type
            archive.addfile(member, io.BytesIO(content) if member.isfile() else None)
        member = tarfile.TarInfo("usr/bin/google-chrome-stable")
        member.type = tarfile.SYMTYPE
        member.linkname = "/opt/google/chrome/google-chrome"
        archive.addfile(member)
        member = tarfile.TarInfo("etc/cron.daily/google-chrome")
        member.type = tarfile.SYMTYPE
        member.linkname = "/opt/google/chrome/cron/google-chrome"
        archive.addfile(member)
    controls = tar_bytes([("control", control.encode(), "file"),
                          ("postinst", b"#!/bin/sh\nexit 99\n", "file")])
    path.write_bytes(ar_bytes([("debian-binary", b"2.0\n"),
                               ("control.tar.gz", controls), ("data.tar.gz", payload.getvalue())]))
    return path


class ChromeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_inspection_accepts_chrome_sandbox_but_not_unrelated_package(self):
        source = chrome_deb(self.root / "chrome.deb")
        self.assertEqual(core.inspect_deb(source).name, "google-chrome-stable")
        chrome_deb(source, control=CONTROL.replace("google-chrome-stable", "unrelated-app"))
        with self.assertRaises(core.BackendError):
            core.inspect_deb(source)

    def test_sandbox_exception_requires_regular_root_owned_4755_file(self):
        for options in ({"mode": 0o6755}, {"uid": 1000}, {"sandbox_type": tarfile.DIRTYPE}):
            with self.subTest(options=options), self.assertRaises(core.BackendError):
                core.inspect_deb(chrome_deb(self.root / "invalid.deb", **options))

    def test_chrome_conversion_uses_native_metadata_without_debian_scripts_or_cron(self):
        source = chrome_deb(self.root / "chrome.deb")
        installer = core.Installer(self.root / "cache", lambda _: None)
        with patch.object(core, "_compatible_debtap", side_effect=AssertionError("Chrome must use its native recipe")):
            with installer.prepare(source) as prepared:
                package = installer.convert(prepared)
                metadata = core._package_info(package)
                self.assertEqual(metadata["pkgname"], ["google-chrome"])
                self.assertEqual(metadata["pkgver"], ["156.0.8078.79-1"])
                self.assertIn("ttf-liberation", metadata["depend"])
                self.assertNotIn("dpkg", metadata["depend"])
                with tarfile.open(package) as archive:
                    names = set(archive.getnames())
                    self.assertNotIn(".INSTALL", names)
                    self.assertNotIn("etc/cron.daily/google-chrome", names)
                    self.assertNotIn("opt/google/chrome/cron/google-chrome", names)
                    self.assertEqual(archive.extractfile("etc/cron.daily-settings").read(), b"keep this configuration")
                    self.assertEqual(archive.extractfile("opt/google/chrome/cron-settings").read(), b"keep this too")
                    sandbox = archive.getmember("opt/google/chrome/chrome-sandbox")
                    self.assertEqual((sandbox.mode, sandbox.uid, sandbox.gid), (0o4755, 0, 0))
                    self.assertEqual(archive.getmember("usr/bin/google-chrome").linkname, "google-chrome-stable")
                    self.assertEqual(archive.extractfile("usr/share/icons/hicolor/48x48/apps/google-chrome.png").read(), b"icon")
                    for license_path in ("opt/google/chrome/WidevineCdm/LICENSE",
                                         "usr/share/licenses/google-chrome/Widevine-LICENSE.txt"):
                        self.assertEqual(archive.extractfile(license_path).read(), b"Widevine license")
        self.assertFalse(package.exists())

    def test_converted_sandbox_is_rejected_when_package_identity_changes(self):
        source = chrome_deb(self.root / "chrome.deb")
        installer = core.Installer(self.root / "cache", lambda _: None)
        with installer.prepare(source) as prepared:
            package = installer.convert(prepared)
            forged = self.root / "forged.pkg.tar.zst"
            with tarfile.open(package) as original, tarfile.open(forged, "w:zst") as target:
                for member in original:
                    stream = original.extractfile(member) if member.isfile() else None
                    if member.name == ".PKGINFO":
                        data = stream.read().replace(b"pkgname = google-chrome\n", b"pkgname = unrelated-app\n")
                        member.size = len(data)
                        stream = io.BytesIO(data)
                    target.addfile(member, stream)
            with self.assertRaises(core.BackendError), patch.object(core, "_query", side_effect=AssertionError("must stop before pacman")):
                installer.install(forged)

    def test_installed_chrome_maps_debian_name_to_arch_package(self):
        info = core.inspect_deb(chrome_deb(self.root / "chrome.deb"))
        with patch.object(core, "_query", return_value=subprocess.CompletedProcess([], 0, "google-chrome 156.0.8078.79-1\n", "")) as query:
            self.assertTrue(core.already_installed(info))
        self.assertEqual(query.call_args.args[0][-1], "google-chrome")
