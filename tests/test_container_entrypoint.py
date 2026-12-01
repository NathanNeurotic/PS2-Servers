"""The Core container must be able to start every server the desktop has.

The container entry point builds each command line from environment variables
through the launcher's own registry, so a desktop setting cannot exist without
a container name for it. These tests pin that, and that the resulting command
lines are ones the servers accept.
"""

import importlib.util
import os
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DOCKER = os.path.join(_ROOT, "packaging", "docker")

_spec = importlib.util.spec_from_file_location(
    "container_entrypoint", os.path.join(_DOCKER, "entrypoint.py"))
entrypoint = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(entrypoint)

from launcher.servers import REGISTRY  # noqa: E402


def _read(name):
    with open(os.path.join(_DOCKER, name), "r", encoding="utf-8") as handle:
        return handle.read()


class ContainerCommandLines(unittest.TestCase):
    def test_default_is_read_only_udpfs_on_fixed_ports(self):
        self.assertEqual(entrypoint.server_commands({}), [("udpfs", [
            "--root-dir", "/games", "--port", str(0xF5F6), "--data-port", "62967",
            "--tx-delay-ms", "0.0", "--peer-timeout", "3600", "--read-only"])])

    def test_every_desktop_server_starts_from_servers_alone(self):
        env = {"SERVERS": ",".join(REGISTRY), "SMBV2_PASSWORD": "a long password",
               "SMBV3_OPEN_SHARE": "1", "XDG_CONFIG_HOME": _ROOT}
        commands = dict(entrypoint.server_commands(env))
        self.assertEqual(set(commands), set(REGISTRY))
        self.assertEqual(commands["udpbd"], ["--virtual-exfat", "/games", "-r"])
        self.assertIn("--open", commands["smbv3"])
        self.assertEqual(commands["smbv2"][-2:], ["--user", "ps2:a long password"])
        self.assertEqual(commands["nfs"], ["--root-dir", "/games"])

    def test_every_desktop_field_has_a_container_name(self):
        for key, server in REGISTRY.items():
            for field in server.fields:
                name = "{}_{}".format(key, field.key).upper()
                value = "1" if field.kind == "bool" else "x"
                with self.subTest(name=name):
                    self.assertEqual(
                        entrypoint.server_values(key, {name: value})[field.key],
                        True if field.kind == "bool" else "x")

    def test_ro_0_allows_writes_and_one_server_can_differ(self):
        env = {"SERVERS": "udpfs,smbv1,nfs", "RO": "0", "SMBV1_READ_ONLY": "1"}
        commands = dict(entrypoint.server_commands(env))
        self.assertNotIn("--read-only", commands["udpfs"])
        self.assertIn("--read-only", commands["smbv1"])
        self.assertIn("--allow-writes", commands["nfs"])

    def test_empty_values_keep_the_defaults(self):
        # Compose and Kubernetes often pass a variable that is set but empty.
        env = {"SERVERS": "", "RO": "", "GAMES": "", "UDPFS_DATA_PORT": "",
               "UDPFS_ENABLE_COMPRESSION": ""}
        self.assertEqual(entrypoint.server_commands(env), entrypoint.server_commands({}))
        commands = dict(entrypoint.server_commands({"SERVERS": "udpfs,nfs", "RO": ""}))
        self.assertIn("--read-only", commands["udpfs"])
        self.assertNotIn("--allow-writes", commands["nfs"])

    def test_choices_and_folders_reach_the_command_line(self):
        env = {"SERVERS": "udpfs,http,udpbd", "GAMES": "/mnt/ps2",
               "UDPFS_PROTOCOL_MODE": "modulo", "UDPFS_VERBOSE": "1",
               "HTTP_CATALOG_PROFILE": "riptopl-path-aware", "HTTP_RECURSIVE": "yes",
               "UDPBD_IMAGE_FILE": "/mnt/ps2/disk.img"}
        commands = dict(entrypoint.server_commands(env))
        self.assertIn("/mnt/ps2", commands["udpfs"])
        self.assertEqual(commands["udpfs"][-3:], ["--protocol-mode", "modulo", "--verbose"])
        self.assertEqual(commands["http"][:5], [
            "--root-dir", "/mnt/ps2", "--catalog-profile", "riptopl-path-aware", "--recursive"])
        self.assertEqual(commands["udpbd"], ["/mnt/ps2/disk.img", "-r"])

    def test_mistakes_are_refused_with_the_name_at_fault(self):
        for env, word in (({"SERVERS": "udpfs,ftp"}, "ftp"),
                          ({"SERVERS": "udpfs,udpfs"}, "twice"),
                          ({"SERVERS": " , "}, "empty"),
                          ({"RO": "maybe"}, "RO"),
                          ({"SERVERS": "retroachievements",
                            "XDG_CONFIG_HOME": "/nonexistent"}, "/nonexistent"),
                          ({"UDPFS_READ_ONLY": "si"}, "UDPFS_READ_ONLY"),
                          # Spaces alone are not empty: refused, not read as 0 (writable).
                          ({"RO": " "}, "RO"),
                          ({"SERVERS": "smbv1", "SMBV1_READ_ONLY": "\t"}, "SMBV1_READ_ONLY")):
            with self.subTest(env=env):
                with self.assertRaises(ValueError) as caught:
                    entrypoint.server_commands(env)
                self.assertIn(word, str(caught.exception))

    def test_the_servers_do_not_see_ro_again(self):
        # UDPFS reads RO itself, so UDPFS_READ_ONLY=0 only works if RO stays out of its environment.
        seen = {}

        def run_all(commands):
            seen["ro"] = os.environ.get("RO")
            seen["udpfs"] = dict(commands)["udpfs"]
            return 0

        saved = os.environ.get("RO")
        os.environ["RO"] = "1"  # as the image sets it
        try:
            with mock.patch.object(entrypoint, "run_all", run_all), \
                    mock.patch.object(entrypoint.os, "chdir"):
                self.assertEqual(0, entrypoint.main(
                    [], {"SERVERS": "udpfs,smbv1", "RO": "1", "UDPFS_READ_ONLY": "0"}))
        finally:
            os.environ.pop("RO", None)
            if saved is not None:
                os.environ["RO"] = saved
        self.assertIsNone(seen["ro"])
        self.assertNotIn("--read-only", seen["udpfs"])

    def test_an_empty_ro_keeps_an_explicit_command_read_only(self):
        # With its own command line UDPFS reads RO itself, and it reads "" as 0.
        class Exec(Exception):
            pass

        seen = {}

        def execv(path, args):
            seen["ro"] = os.environ.get("RO")
            raise Exec  # execv does not return

        saved = os.environ.get("RO")
        try:
            for value, expected in (("", "1"), (" ", "1"), ("0", "0"), ("1", "1")):
                os.environ["RO"] = value
                with self.subTest(ro=value):
                    with mock.patch.object(entrypoint.os, "execv", execv), \
                            mock.patch.object(entrypoint.os, "chdir"), self.assertRaises(Exec):
                        entrypoint.main(["udpfs", "--root-dir", "/games"], {})
                    self.assertEqual(seen["ro"], expected)
        finally:
            os.environ.pop("RO", None)
            if saved is not None:
                os.environ["RO"] = saved

    def test_a_password_never_reaches_the_log(self):
        args = dict(entrypoint.server_commands(
            {"SERVERS": "smbv3", "SMBV3_PASSWORD": "hunter2hunter2"}))["smbv3"]
        self.assertNotIn("hunter2", entrypoint._redact(args))
        self.assertIn("--user ps2:***", entrypoint._redact(args))


class ContainerImageContents(unittest.TestCase):
    def test_image_ships_every_python_server_directory(self):
        dockerfile = _read("Dockerfile")
        ignore = _read("Dockerfile.dockerignore")
        for server in REGISTRY.values():
            folder = os.path.basename(server.module_dir)
            with self.subTest(folder=folder):
                self.assertIn("COPY {0}/ {0}/".format(folder), dockerfile)
                self.assertIn("!{}/**".format(folder), ignore)


if __name__ == "__main__":
    unittest.main()
