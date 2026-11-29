import hashlib
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from unittest import mock

from launcher import self_update as su


class VersionTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(su.parse_version("v0.9.8"), (0, 9, 8))
        self.assertEqual(su.parse_version("1.0"), (1, 0))
        self.assertIsNone(su.parse_version("v1.0.0-rc1"))
        self.assertIsNone(su.parse_version(""))

    def test_newer(self):
        self.assertTrue(su.is_newer("v0.9.9", "0.9.8"))
        self.assertTrue(su.is_newer("v0.10.0", "0.9.8"))
        self.assertTrue(su.is_newer("v1.0", "0.9.8"))
        self.assertFalse(su.is_newer("v0.9.8", "0.9.8"))
        self.assertFalse(su.is_newer("v0.9.8.0", "0.9.8"))
        self.assertFalse(su.is_newer("v0.9.7", "0.9.8"))
        self.assertFalse(su.is_newer("v1.0.0-rc1", "0.9.8"))
        # an installed test build is offered the stable release of its number
        self.assertTrue(su.is_newer("v0.9.8", "0.9.8-rc1"))
        self.assertTrue(su.is_newer("v0.9.9", "0.9.8-rc1"))
        self.assertFalse(su.is_newer("v0.9.7", "0.9.8-rc1"))
        self.assertFalse(su.is_newer("v0.9.9", ""))


class ReleaseTests(unittest.TestCase):
    def test_parse_release(self):
        release = su.parse_release({
            "tag_name": "v0.9.9", "html_url": "https://example/rel",
            "assets": [{"name": "a.zip", "browser_download_url": "https://x/a.zip"}]})
        self.assertEqual(release["assets"], {"a.zip": "https://x/a.zip"})
        self.assertEqual(release["tag"], "v0.9.9")

    def test_prerelease_refused(self):
        with self.assertRaises(su.UpdateError):
            su.parse_release({"tag_name": "v1.0.0", "prerelease": True})
        with self.assertRaises(su.UpdateError):
            su.parse_release({"message": "Not Found"})

    def test_checksum(self):
        digest = "a" * 64
        self.assertEqual(su.parse_checksum(digest + "  PS2Servers-linux-x64\n", "PS2Servers-linux-x64"), digest)
        self.assertEqual(su.parse_checksum(digest + " *x.zip", "x.zip"), digest)
        self.assertEqual(su.parse_checksum(digest.upper(), "x.zip"), digest)
        with self.assertRaises(su.UpdateError):
            su.parse_checksum(digest + "  other.zip", "x.zip")
        with self.assertRaises(su.UpdateError):
            su.parse_checksum("not a hash  x.zip", "x.zip")


class DetectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name

    def _exe(self, *parts):
        path = os.path.join(self.root, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "wb").close()
        return path

    def test_windows(self):
        exe = self._exe("PS2Servers-windows-x64", "PS2Servers.exe")
        got = su.detect_install("Windows", "AMD64", exe, {}, 64, onefile=True)
        self.assertEqual((got.asset, got.mode, got.target), ("PS2Servers-windows-x64.zip", "dir", os.path.dirname(exe)))
        got = su.detect_install("Windows", "x86", exe, {}, 32, onefile=True)
        self.assertEqual(got.asset, "PS2Servers-windows-x86.zip")
        got = su.detect_install("Windows", "AMD64", exe, {}, 64, onefile=False)
        self.assertEqual(got.asset, "PS2Servers-windows-x64-portable.zip")

    def test_linux(self):
        exe = self._exe("bin", "PS2Servers")
        got = su.detect_install("Linux", "x86_64", exe, {}, onefile=True)
        self.assertEqual((got.asset, got.mode, got.target), ("PS2Servers-linux-x64", "file", exe))
        got = su.detect_install("Linux", "x86_64", exe, {"APPIMAGE": "/home/u/PS2Servers-x86_64.AppImage"}, onefile=False)
        self.assertEqual((got.asset, got.mode, got.target),
                         ("PS2Servers-x86_64.AppImage", "file", "/home/u/PS2Servers-x86_64.AppImage"))
        self.assertIsNone(su.detect_install("Linux", "aarch64", exe, {}))
        got = su.detect_install("Linux", "x86_64", exe, {}, onefile=False)
        self.assertEqual((got.asset, got.mode), ("PS2Servers-linux-x64-portable.tar.gz", "dir"))

    def test_onefile_told_apart_without_marker(self):
        folder = os.path.join(self.root, "app")
        self.assertTrue(su._is_onefile(folder, {"NUITKA_ONEFILE_PARENT": "123"}, os.path.join(folder, "python")))
        self.assertFalse(su._is_onefile(folder, {}, os.path.join(folder, "PS2Servers")))
        self.assertTrue(su._is_onefile(folder, {}, "/tmp/onefile_123/PS2Servers"))

    def test_macos(self):
        exe = self._exe("Applications", "PS2Servers.app", "Contents", "MacOS", "PS2Servers")
        app = os.path.join(self.root, "Applications", "PS2Servers.app")
        got = su.detect_install("Darwin", "arm64", exe, {})
        self.assertEqual((got.asset, got.mode, got.target), ("PS2Servers-macos-arm64.zip", "app", app))
        self.assertEqual(su.detect_install("Darwin", "x86_64", exe, {}).asset, "PS2Servers-macos-x64.zip")
        self.assertIsNone(su.detect_install("Darwin", "arm64", self._exe("loose", "PS2Servers"), {}))

    def test_source_checkout(self):
        with mock.patch("launcher.servers.is_frozen", return_value=False):
            self.assertIsNone(su.detect_install())


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name

    def test_zip_layout(self):
        archive = os.path.join(self.root, "a.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("PS2Servers-windows-x64/PS2Servers.exe", b"new")
            zf.writestr("PS2Servers-windows-x64/README.md", b"doc")
        dest = os.path.join(self.root, "out")
        su.extract(archive, dest, system="Windows")
        self.assertEqual(su.payload_root(dest, "dir"), os.path.join(dest, "PS2Servers-windows-x64"))

    def test_zip_slip_refused(self):
        archive = os.path.join(self.root, "bad.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("../evil.txt", b"x")
        with self.assertRaises(su.UpdateError):
            su.extract(archive, os.path.join(self.root, "out"), system="Windows")
        self.assertFalse(os.path.exists(os.path.join(self.root, "evil.txt")))

    def test_tar_link_escape_refused(self):
        archive = os.path.join(self.root, "bad.tar.gz")
        with tarfile.open(archive, "w:gz") as tar:
            info = tarfile.TarInfo("ps2servers.dist/link")
            info.type = tarfile.SYMTYPE
            info.linkname = "../../outside"
            tar.addfile(info)
        with self.assertRaises(su.UpdateError):
            su.extract(archive, os.path.join(self.root, "out"))

    def test_two_top_folders_refused(self):
        dest = os.path.join(self.root, "out")
        os.makedirs(os.path.join(dest, "a"))
        os.makedirs(os.path.join(dest, "b"))
        with self.assertRaises(su.UpdateError):
            su.payload_root(dest, "dir")


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = os.path.join(self.tmp.name, "PS2Servers")
        with open(self.target, "wb") as f:
            f.write(b"old")
        self.install = su.Install("PS2Servers-linux-x64", "file", self.target, self.target)
        self.release = {"tag": "v9.9.9", "page": "", "assets": {
            "PS2Servers-linux-x64": "https://x/bin", "PS2Servers-linux-x64.sha256.txt": "https://x/sum"}}

    def _fake_download(self, payload):
        def download(url, path, progress=None):
            with open(path, "wb") as f:
                f.write(payload)
            return hashlib.sha256(payload).hexdigest()
        return download

    def test_good_hash_is_staged_and_target_untouched(self):
        payload = b"new build"
        with mock.patch.object(su, "fetch_text", return_value=hashlib.sha256(payload).hexdigest() + "  PS2Servers-linux-x64"), \
                mock.patch.object(su, "download", self._fake_download(payload)):
            staged, workdir = su.prepare(self.install, self.release)
        self.addCleanup(lambda: __import__("shutil").rmtree(workdir, ignore_errors=True))
        with open(staged, "rb") as f:
            self.assertEqual(f.read(), payload)
        with open(self.target, "rb") as f:
            self.assertEqual(f.read(), b"old")

    def test_bad_hash_refused_and_cleaned(self):
        made = []
        real_mkdtemp = tempfile.mkdtemp

        def mkdtemp(**kw):
            made.append(real_mkdtemp(**kw))
            return made[-1]

        with mock.patch.object(su, "fetch_text", return_value="0" * 64 + "  PS2Servers-linux-x64"), \
                mock.patch.object(su, "download", self._fake_download(b"tampered")), \
                mock.patch.object(su.tempfile, "mkdtemp", mkdtemp):
            with self.assertRaises(su.UpdateError):
                su.prepare(self.install, self.release)
        self.assertFalse(os.path.exists(made[0]))
        with open(self.target, "rb") as f:
            self.assertEqual(f.read(), b"old")

    def test_not_enough_space_refused(self):
        payload = b"x" * 1024
        full = mock.Mock(free=1024)
        with mock.patch.object(su, "fetch_text", return_value=hashlib.sha256(payload).hexdigest()), \
                mock.patch.object(su, "download", self._fake_download(payload)), \
                mock.patch.object(su.shutil, "disk_usage", return_value=full):
            with self.assertRaises(su.UpdateError):
                su.prepare(self.install, self.release)
        with open(self.target, "rb") as f:
            self.assertEqual(f.read(), b"old")

    def test_incomplete_read_is_update_error(self):
        import http.client
        with mock.patch.object(su, "_open", side_effect=http.client.IncompleteRead(b"")):
            with self.assertRaises(su.UpdateError):
                su.fetch_latest()

    def test_settings_choice_kept(self):
        install_dir = os.path.join(self.tmp.name, "inst")
        payload = os.path.join(self.tmp.name, "new")
        os.makedirs(install_dir)
        os.makedirs(payload)
        open(os.path.join(payload, "portable.txt"), "w").close()
        dir_install = su.Install("PS2Servers-linux-x64-portable.tar.gz", "dir", install_dir, "x")
        su._keep_settings_choice(dir_install, payload)
        self.assertFalse(os.path.exists(os.path.join(payload, "portable.txt")))
        open(os.path.join(payload, "portable.txt"), "w").close()
        open(os.path.join(install_dir, "portable.txt"), "w").close()
        su._keep_settings_choice(dir_install, payload)
        self.assertTrue(os.path.exists(os.path.join(payload, "portable.txt")))

    def test_missing_asset(self):
        self.release["assets"].pop("PS2Servers-linux-x64.sha256.txt")
        with self.assertRaises(su.UpdateError):
            su.prepare(self.install, self.release)


@unittest.skipIf(sys.platform.startswith("win") or sys.platform == "darwin", "POSIX sh helper, Linux cp")
class UnixHelperTests(unittest.TestCase):
    """Runs the real helper script against a process that has already exited."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name

    def _run(self, mode, payload, target, launch):
        workdir = os.path.join(self.root, "work")
        os.makedirs(workdir, exist_ok=True)
        script = os.path.join(workdir, "apply-update.sh")
        with open(script, "w") as f:
            f.write(su.UNIX_HELPER)
        dead = subprocess.Popen(["true"])
        dead.wait()
        subprocess.run(["/bin/sh", script, str(dead.pid), "0", mode, payload, target, launch, workdir],
                       check=True, timeout=60)
        return workdir

    def test_file_mode_overwrites_in_place(self):
        target = os.path.join(self.root, "PS2Servers")
        with open(target, "wb") as f:
            f.write(b"old binary")
        os.chmod(target, 0o755)
        inode = os.stat(target).st_ino
        new = os.path.join(self.root, "new-bin")
        with open(new, "wb") as f:
            f.write(b"new binary!")
        marker = os.path.join(self.root, "launched")
        launch = os.path.join(self.root, "launch.sh")
        with open(launch, "w") as f:
            f.write("#!/bin/sh\ntouch '{}'\n".format(marker))
        os.chmod(launch, 0o755)
        workdir = self._run("file", new, target, launch)
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"new binary!")
        self.assertEqual(os.stat(target).st_ino, inode)  # same file, no rename
        self.assertTrue(os.access(target, os.X_OK))
        self.assertFalse(os.path.exists(workdir))
        for _ in range(50):
            if os.path.exists(marker):
                break
            time.sleep(0.1)
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(sorted(os.listdir(self.root)), ["PS2Servers", "launch.sh", "launched", "new-bin"])

    def test_dir_mode_keeps_user_files(self):
        target = os.path.join(self.root, "app")
        os.makedirs(os.path.join(target, "data"))
        for name, body in (("PS2Servers", b"old"), ("data/settings.json", b"{}"),
                           ("old.bak", b"user backup"), ("portable.txt", b"p")):
            with open(os.path.join(target, name), "wb") as f:
                f.write(body)
        new = os.path.join(self.root, "new")
        os.makedirs(os.path.join(new, "lib"))
        for name, body in (("PS2Servers", b"new"), ("lib/x.so", b"lib"), ("portable.txt", b"p")):
            with open(os.path.join(new, name), "wb") as f:
                f.write(body)
        self._run("dir", new, target, "/bin/true")

        def read(name):
            with open(os.path.join(target, name), "rb") as f:
                return f.read()
        self.assertEqual(read("PS2Servers"), b"new")
        self.assertEqual(read("lib/x.so"), b"lib")
        self.assertEqual(read("data/settings.json"), b"{}")
        self.assertEqual(read("old.bak"), b"user backup")
        self.assertFalse(any(n.endswith((".new", ".NEW")) for n in os.listdir(target)))


class WindowsCommandTests(unittest.TestCase):
    def test_command_wrapped_for_cmd_c(self):
        seen = {}

        def popen(command, **kw):
            seen["command"] = command
            return mock.Mock()

        work = tempfile.mkdtemp(prefix="ps2 servers update ")
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))
        install = su.Install("x.zip", "dir", r"C:\Users\Test User\PS2Servers", r"C:\Users\Test User\PS2Servers\PS2Servers.exe")
        with mock.patch.object(su.subprocess, "Popen", popen):
            su.start_helper(install, r"C:\Temp\new dir", work, system="Windows")
        command = seen["command"]
        self.assertIsInstance(command, str)
        self.assertTrue(command.startswith('cmd.exe /d /c ""'))
        self.assertTrue(command.endswith('"'))
        self.assertIn('"C:\\Users\\Test User\\PS2Servers"', command)


class WindowsHelperTextTests(unittest.TestCase):
    def test_script_shape(self):
        text = su.WINDOWS_HELPER
        self.assertIn("robocopy", text)
        self.assertNotIn(".bak", text.lower())
        self.assertNotIn("move ", text.lower())
        text.encode("ascii")


if __name__ == "__main__":
    unittest.main()
