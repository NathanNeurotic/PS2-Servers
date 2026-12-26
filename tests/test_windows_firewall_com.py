"""Windows 7+ COM firewall setup/removal tests (issue #391).

Windows 7 does not ship the NetSecurity PowerShell module (*-NetFirewallRule),
which was introduced in Windows 8 / Server 2012. All firewall queries, rule
creation, and rule removal must use the Vista+ HNetCfg.FwPolicy2 /
HNetCfg.FWRule COM API and PowerShell 2.0-compatible syntax.
"""

import os
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from launcher import gui, windows_setup  # noqa: E402

FORBIDDEN_WIN8_CMDLETS = (
    "Get-NetFirewallRule",
    "New-NetFirewallRule",
    "Remove-NetFirewallRule",
)


def _ok_result(stdout="SETUP_CHANGED=True\n"):
    return mock.Mock(returncode=0, stdout=stdout, stderr="")


class WindowsFirewallComTests(unittest.TestCase):
    def _capture_apply(self, key, values, stdout="SETUP_CHANGED=True\n",
                       program_path=r"C:\PS2Servers\PS2Servers.exe"):
        with mock.patch.object(windows_setup, "is_windows", return_value=True), \
             mock.patch.object(windows_setup, "_server_program_path",
                               return_value=program_path), \
             mock.patch.object(windows_setup, "_powershell",
                               return_value=_ok_result(stdout)) as ps:
            res = windows_setup.apply_setup(key, values)
        return ps.call_args.args[0], res

    def _capture_needs(self, key, values, stdout=""):
        notes = []
        with mock.patch.object(windows_setup, "is_windows", return_value=True), \
             mock.patch.object(windows_setup, "_server_program_path",
                               return_value=r"C:\PS2Servers\PS2Servers.exe"), \
             mock.patch.object(windows_setup, "_powershell",
                               return_value=_ok_result(stdout)) as ps:
            needed = windows_setup.needs_setup(key, values, log=notes.append)
        return ps.call_args.args[0], needed, notes

    def _capture_remove(self, stdout="SETUP_CHANGED=True\n"):
        with mock.patch.object(windows_setup, "is_windows", return_value=True), \
             mock.patch.object(windows_setup, "_powershell",
                               return_value=_ok_result(stdout)) as ps:
            res = windows_setup.remove_setup()
        return ps.call_args.args[0], res

    def test_no_win8_firewall_cmdlets_in_any_generated_script(self):
        cases = [
            ("smbv1", {"port": "1025"}),
            ("udpfs", {"port": "62966", "data_port": "62967"}),
            ("http", {"port": "1100"}),
            ("nfs", {}),
            ("udpbd", {}),
            ("retroachievements", {"mode": "caduceus", "lan_viewer": True}),
            ("directlink", {"server_ip": "192.168.137.1"}),
        ]
        for key, values in cases:
            with self.subTest(phase="needs_setup", key=key):
                script, _, _ = self._capture_needs(key, values)
                for cmdlet in FORBIDDEN_WIN8_CMDLETS:
                    self.assertNotIn(cmdlet, script)
            with self.subTest(phase="apply_setup", key=key):
                script, _ = self._capture_apply(key, values)
                for cmdlet in FORBIDDEN_WIN8_CMDLETS:
                    self.assertNotIn(cmdlet, script)

        remove_script, _ = self._capture_remove()
        for cmdlet in FORBIDDEN_WIN8_CMDLETS:
            self.assertNotIn(cmdlet, remove_script)

    def test_apply_setup_uses_com_and_sets_protocol_before_local_ports(self):
        script, res = self._capture_apply("smbv1", {"port": "1025"})
        self.assertTrue(res["changed"])
        self.assertFalse(res["restart_needed"])
        self.assertIn("New-Object -ComObject HNetCfg.FwPolicy2", script)
        self.assertIn("New-Object -ComObject HNetCfg.FWRule", script)
        self.assertIn("$rule.Direction = 1", script)
        self.assertIn("$rule.Action = 1", script)
        self.assertIn("$rule.Enabled = $true", script)
        self.assertIn("$rule.Profiles = 2147483647", script)
        self.assertIn("$rule.Protocol = 256", script)
        self.assertIn("$rule.ApplicationName = '{}'".format(
            os.path.abspath(r"C:\PS2Servers\PS2Servers.exe")), script)
        # Port rule: Protocol MUST precede LocalPorts for INetFwRule COM.
        proto_idx = script.index("$rule.Protocol = 6")
        port_idx = script.index("$rule.LocalPorts = '1025'")
        self.assertLess(proto_idx, port_idx)
        self.assertIn("$fw.Rules.Remove($ruleName)", script)
        self.assertIn("$fw.Rules.Add($rule)", script)

    def test_apply_setup_udp_and_directlink_local_address(self):
        udp_script, _ = self._capture_apply("udpfs", {"port": "62966", "data_port": "62967"})
        proto_idx = udp_script.index("$rule.Protocol = 17")
        port_idx = udp_script.index("$rule.LocalPorts = '62966'")
        self.assertLess(proto_idx, port_idx)
        self.assertIn("$rule.LocalPorts = '62967'", udp_script)

        dl_script, _ = self._capture_apply("directlink", {"server_ip": "192.168.137.1"})
        self.assertNotIn("$rule.ApplicationName", dl_script)
        dl_proto_idx = dl_script.index("$rule.Protocol = 17")
        dl_port_idx = dl_script.index("$rule.LocalPorts = '67'")
        self.assertLess(dl_proto_idx, dl_port_idx)
        self.assertIn("$rule.LocalAddresses = '192.168.137.1'", dl_script)

    def test_apply_setup_escapes_single_quotes_in_program_path(self):
        quoted_path = r"C:\Users\O'Brien\PS2Servers.exe"
        script, _ = self._capture_apply("http", {"port": "1100"}, program_path=quoted_path)
        expected = os.path.abspath(quoted_path).replace("'", "''")
        self.assertIn("$rule.ApplicationName = '{}'".format(expected), script)

    def test_apply_setup_error_handling(self):
        with mock.patch.object(windows_setup, "is_windows", return_value=True), \
             mock.patch.object(windows_setup, "_powershell",
                               return_value=mock.Mock(returncode=1, stdout="", stderr="Access denied")):
            with self.assertRaises(windows_setup.WindowsSetupError):
                windows_setup.apply_setup("http", {"port": "1100"})

        with mock.patch.object(windows_setup, "is_windows", return_value=True), \
             mock.patch.object(windows_setup, "_powershell",
                               side_effect=subprocess.TimeoutExpired("ps", 120)):
            with self.assertRaises(windows_setup.WindowsSetupError):
                windows_setup.apply_setup("http", {"port": "1100"})

        with mock.patch.object(windows_setup, "is_windows", return_value=True), \
             mock.patch.object(windows_setup, "_powershell",
                               side_effect=OSError("no powershell")):
            with self.assertRaises(windows_setup.WindowsSetupError):
                windows_setup.apply_setup("http", {"port": "1100"})

    def test_remove_setup_collects_names_before_removing(self):
        script, res = self._capture_remove(stdout="Removed PS2 Servers firewall rules: 2\nSETUP_CHANGED=True\n")
        self.assertTrue(res["changed"])
        self.assertIn("New-Object -ComObject HNetCfg.FwPolicy2", script)
        self.assertIn("'PS2 Servers - *'", script)
        collect_idx = script.index("foreach ($rule in $fw.Rules)")
        remove_idx = script.index("$fw.Rules.Remove($name)")
        self.assertLess(collect_idx, remove_idx)

        _, unchanged = self._capture_remove(stdout="No PS2 Servers firewall rules found.\nSETUP_CHANGED=False\n")
        self.assertFalse(unchanged["changed"])

    def test_needs_setup_checks_service_and_active_profiles(self):
        script, needed, notes = self._capture_needs("udpfs", {}, stdout="FIREWALL_OFF\n")
        self.assertFalse(needed)
        self.assertTrue(any("skipping firewall setup" in n for n in notes), notes)
        self.assertIn("Get-Service -Name mpssvc", script)
        self.assertIn("CurrentProfileTypes", script)
        self.assertIn("FirewallEnabled($p)", script)
        self.assertIn("@(1, 2, 4)", script)

        _, needed_missing, notes_missing = self._capture_needs(
            "udpfs", {}, stdout="NEED_RULE=PS2 Servers - App\n")
        self.assertTrue(needed_missing)
        self.assertTrue(any("PS2 Servers - App" in n for n in notes_missing))

        _, needed_clean, notes_clean = self._capture_needs("udpfs", {}, stdout="")
        self.assertFalse(needed_clean)
        self.assertEqual(notes_clean, [])

    def test_remove_ps1_script_is_win7_compatible(self):
        ps1_path = os.path.join(ROOT, "tools", "remove-windows-firewall-rules.ps1")
        with open(ps1_path, "r", encoding="utf-8") as handle:
            content = handle.read()
        for cmdlet in FORBIDDEN_WIN8_CMDLETS:
            self.assertNotIn(cmdlet, content)
        self.assertNotIn("#Requires -RunAsAdministrator", content)
        self.assertIn("HNetCfg.FwPolicy2", content)
        self.assertIn("PS2 Servers - *", content)
        self.assertIn("WindowsPrincipal", content)

    def test_gui_does_not_cache_firewall_off_result(self):
        app = object.__new__(gui.LauncherApp)
        app._append_log = mock.Mock()
        app._remember_firewall_ok = mock.Mock()
        app._launch_server = mock.Mock()
        app.ignore_firewall_var = mock.Mock()
        app.ignore_firewall_var.get.return_value = False

        app._handle_windows_setup_check(
            "udpfs", {"port": "62966"}, setup_needed=False, error=None,
            notes=["Windows Firewall is off or service is not running; skipping firewall setup"],
            fingerprint="fp-off",
        )
        app._remember_firewall_ok.assert_not_called()
        app._launch_server.assert_called_once()

        app._remember_firewall_ok.reset_mock()
        app._launch_server.reset_mock()
        app._handle_windows_setup_check(
            "udpfs", {"port": "62966"}, setup_needed=False, error=None,
            notes=[], fingerprint="fp-clean",
        )
        app._remember_firewall_ok.assert_called_once_with("fp-clean")
        app._launch_server.assert_called_once()

    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell syntax check")
    def test_powershell_syntax_of_all_firewall_scripts(self):
        scripts = {
            "needs_setup": self._capture_needs("udpfs", {"port": "62966", "data_port": "62967"})[0],
            "apply_setup_udpfs": self._capture_apply("udpfs", {"port": "62966", "data_port": "62967"})[0],
            "apply_setup_directlink": self._capture_apply("directlink", {"server_ip": "192.168.137.1"})[0],
            "remove_setup": self._capture_remove()[0],
        }
        ps1_path = os.path.join(ROOT, "tools", "remove-windows-firewall-rules.ps1")
        with open(ps1_path, "r", encoding="utf-8") as handle:
            scripts["remove-windows-firewall-rules.ps1"] = handle.read()

        parser_cmd = (
            "$code = [Console]::In.ReadToEnd();"
            "$tokens = $null; $errs = $null;"
            "[void][System.Management.Automation.Language.Parser]::ParseInput($code, [ref]$tokens, [ref]$errs);"
            "if ($errs -and $errs.Count -gt 0) { $errs | ForEach-Object { Write-Error $_.Message }; exit 1 }"
        )
        for name, script_text in scripts.items():
            with self.subTest(script=name):
                res = subprocess.run(
                    [windows_setup._powershell_executable(), "-NoProfile", "-NonInteractive",
                     "-Command", parser_cmd],
                    input=script_text,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)


if __name__ == "__main__":
    unittest.main()
