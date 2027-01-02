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
        self.assertIn("$ErrorActionPreference = 'Stop'", script)
        self.assertIn("Get-Service -Name mpssvc", script)
        self.assertIn("CurrentProfileTypes", script)
        self.assertIn("LocalPolicyModifyState", script)
        self.assertIn("FirewallEnabled($p)", script)
        self.assertIn("@(1, 2, 4)", script)
        self.assertIn("Get-FwRuleOrNull", script)
        self.assertNotIn("catch {}", script)

        _, needed_missing, notes_missing = self._capture_needs(
            "udpfs", {}, stdout="NEED_RULE=PS2 Servers - App\n")
        self.assertTrue(needed_missing)
        self.assertTrue(any("PS2 Servers - App" in n for n in notes_missing))

        _, needed_clean, notes_clean = self._capture_needs("udpfs", {}, stdout="")
        self.assertFalse(needed_clean)
        self.assertEqual(notes_clean, [])

    def test_needs_setup_only_checks_port_rules_not_app_exe_path(self):
        udpfs_script, _, _ = self._capture_needs("udpfs", {})
        self.assertIn("'PS2 Servers - UDPFS discovery UDP 62966'", udpfs_script)
        self.assertNotIn("PS2 Servers - App", udpfs_script)
        self.assertNotIn("ApplicationName", udpfs_script)

        smb_script, _, _ = self._capture_needs("smbv1", {"port": "1025"})
        self.assertIn("'PS2 Servers - SMBv1 TCP 1025'", smb_script)
        self.assertNotIn("PS2 Servers - App", smb_script)
        self.assertNotIn("ApplicationName", smb_script)

        with mock.patch.object(windows_setup, "is_windows", return_value=True), \
             mock.patch.object(windows_setup, "_powershell") as ps:
            self.assertFalse(windows_setup.needs_setup("unknown", {}))
        ps.assert_not_called()

    def test_setup_fingerprint_is_independent_of_exe_path_and_tracks_ports(self):
        with mock.patch.object(windows_setup, "is_windows", return_value=True):
            with mock.patch.object(windows_setup, "_server_program_path",
                                   return_value=r"C:\PS2Servers-1.0.8\PS2Servers.exe"):
                fp_old = windows_setup.setup_fingerprint("udpfs", {})
            with mock.patch.object(windows_setup, "_server_program_path",
                                   return_value=r"C:\PS2Servers-1.0.9\PS2Servers.exe"):
                fp_new = windows_setup.setup_fingerprint("udpfs", {})
            self.assertTrue(fp_old)
            self.assertEqual(fp_old, fp_new)

            fp_pinned = windows_setup.setup_fingerprint("udpfs", {"data_port": "62967"})
            self.assertNotEqual(fp_old, fp_pinned)

            fp_alt_port = windows_setup.setup_fingerprint("udpfs", {"port": "62970"})
            self.assertNotEqual(fp_old, fp_alt_port)

            fp_dl_a = windows_setup.setup_fingerprint("directlink", {"server_ip": "192.168.137.1"})
            fp_dl_b = windows_setup.setup_fingerprint("directlink", {"server_ip": "192.168.138.1"})
            self.assertNotEqual(fp_dl_a, fp_dl_b)

            self.assertEqual(windows_setup.setup_fingerprint("unknown", {}), "")

    def test_gui_remembers_firewall_ok_after_apply_setup_success(self):
        app = object.__new__(gui.LauncherApp)
        app._append_log = mock.Mock()
        app._remember_firewall_ok = mock.Mock()
        app._launch_server = mock.Mock()

        with mock.patch.object(gui.windows_setup, "is_windows", return_value=True):
            expected_fp = windows_setup.setup_fingerprint("udpfs", {})
            app._finish_windows_setup_success(
                "udpfs", {}, {"output": "Creating firewall rule: PS2 Servers - UDPFS discovery UDP 62966",
                              "restart_needed": False},
            )
        app._remember_firewall_ok.assert_called_once_with(expected_fp)
        app._launch_server.assert_called_once_with("udpfs", {})

        allow_app = object.__new__(gui.LauncherApp)
        allow_app._append_log = mock.Mock()
        allow_app._firewall_ok = set()
        allow_app._save = mock.Mock()
        with mock.patch.object(gui.messagebox, "showinfo"):
            allow_app._finish_allow_success({"output": "ok"}, fingerprints=["fp-a", "fp-b"])
        self.assertEqual(allow_app._firewall_ok, {"fp-a", "fp-b"})
        allow_app._save.assert_called_once()

    def test_gui_cleanup_invalidates_inflight_firewall_cache_writes(self):
        app = object.__new__(gui.LauncherApp)
        app._append_log = mock.Mock()
        app._launch_server = mock.Mock()
        app._save = mock.Mock()
        app._firewall_ok = set()
        app._firewall_cache_gen = 0
        app.ignore_firewall_var = mock.Mock()
        app.ignore_firewall_var.get.return_value = False

        inflight_gen = app._firewall_cache_gen
        # Cleanup starts while the cache is still empty and workers are running.
        app._forget_firewall_ok()
        self.assertEqual(app._firewall_cache_gen, inflight_gen + 1)

        with mock.patch.object(gui.windows_setup, "is_windows", return_value=True), \
             mock.patch.object(gui.messagebox, "showinfo"):
            app._handle_windows_setup_check(
                "udpfs", {"port": "62966"}, setup_needed=False, error=None,
                notes=[], fingerprint="fp-check", cache_gen=inflight_gen,
            )
            app._finish_windows_setup_success(
                "udpfs", {}, {"output": "ok", "restart_needed": False},
                cache_gen=inflight_gen,
            )
            app._finish_allow_success(
                {"output": "ok"}, fingerprints=["fp-allow"], cache_gen=inflight_gen,
            )
        self.assertEqual(app._firewall_ok, set())
        app._save.assert_not_called()
        self.assertEqual(app._launch_server.call_count, 2)

        current_gen = app._firewall_cache_gen
        with mock.patch.object(gui.windows_setup, "is_windows", return_value=True), \
             mock.patch.object(gui.messagebox, "showinfo"):
            expected_udpfs_fp = windows_setup.setup_fingerprint("udpfs", {})
            app._handle_windows_setup_check(
                "udpfs", {"port": "62966"}, setup_needed=False, error=None,
                notes=[], fingerprint="fp-check", cache_gen=current_gen,
            )
            app._finish_windows_setup_success(
                "udpfs", {}, {"output": "ok", "restart_needed": False},
                cache_gen=current_gen,
            )
            app._finish_allow_success(
                {"output": "ok"}, fingerprints=["fp-allow"], cache_gen=current_gen,
            )
        self.assertEqual(app._firewall_ok, {"fp-check", expected_udpfs_fp, "fp-allow"})
        self.assertEqual(app._save.call_count, 3)

    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell runtime check")
    def test_needs_setup_runtime_accepts_existing_port_rule_with_stale_app_path(self):
        base_script, _, _ = self._capture_needs("udpfs", {})

        def run_with_rules(has_port_rule):
            has_port_literal = "$true" if has_port_rule else "$false"
            fake_fw = "\n".join([
                "  Add-Type -TypeDefinition @'",
                "using System.IO;",
                "public class FakeFwRule {",
                "  public string ApplicationName { get; private set; }",
                "  public FakeFwRule(string app) { ApplicationName = app; }",
                "}",
                "public class FakeFwRules {",
                "  private readonly bool _hasPort;",
                "  public FakeFwRules(bool hasPort) { _hasPort = hasPort; }",
                "  public object Item(string name) {",
                "    if (name == \"PS2 Servers - App\") return new FakeFwRule(@\"C:\\OldVersion\\PS2Servers.exe\");",
                "    if (_hasPort && name == \"PS2 Servers - UDPFS discovery UDP 62966\") return new FakeFwRule(null);",
                "    throw new FileNotFoundException(\"not found\");",
                "  }",
                "}",
                "'@",
                "  $fakeRules = New-Object FakeFwRules(" + has_port_literal + ")",
                "  $fw = New-Object PSObject -Property @{ CurrentProfileTypes = 2; LocalPolicyModifyState = 0; Rules = $fakeRules }",
                "  $fw | Add-Member -MemberType ScriptMethod -Name FirewallEnabled -Value { param($p) return $true }",
            ])
            script = base_script.replace(
                "$svc = Get-Service -Name mpssvc -ErrorAction SilentlyContinue",
                "$svc = New-Object PSObject -Property @{ Status = 'Running' }",
                1,
            ).replace(
                "  $fw = New-Object -ComObject HNetCfg.FwPolicy2",
                fake_fw,
                1,
            )
            return subprocess.run(
                [windows_setup._powershell_executable(), "-NoProfile", "-NonInteractive",
                 "-Command", script],
                capture_output=True, text=True, timeout=30,
            )

        res_present = run_with_rules(has_port_rule=True)
        self.assertEqual(res_present.returncode, 0, msg=res_present.stderr or res_present.stdout)
        self.assertEqual(res_present.stdout.strip(), "")

        res_missing = run_with_rules(has_port_rule=False)
        self.assertEqual(res_missing.returncode, 0, msg=res_missing.stderr or res_missing.stdout)
        self.assertEqual(
            res_missing.stdout.strip(),
            "NEED_RULE=PS2 Servers - UDPFS discovery UDP 62966",
        )

    def test_lookup_errors_are_not_blindly_swallowed_and_removal_verifies_result(self):
        apply_script, _ = self._capture_apply("udpfs", {"port": "62966"})
        remove_script, _ = self._capture_remove()
        ps1_path = os.path.join(ROOT, "tools", "remove-windows-firewall-rules.ps1")
        with open(ps1_path, "r", encoding="utf-8") as handle:
            ps1_content = handle.read()

        for label, script in (
            ("apply_setup", apply_script),
            ("remove_setup", remove_script),
            ("remove-windows-firewall-rules.ps1", ps1_content),
        ):
            with self.subTest(script=label):
                self.assertIn("Get-FwRuleOrNull", script)
                self.assertNotIn("catch {}", script)

        self.assertIn("Firewall rule could not be removed", remove_script)
        self.assertIn("Firewall rule could not be removed", ps1_content)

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

    def test_gui_restore_drops_legacy_firewall_ok_and_uses_v2_key(self):
        try:
            import tkinter as tk
        except ImportError:
            raise unittest.SkipTest("no tkinter")
        try:
            root = tk.Tk()
        except tk.TclError:
            raise unittest.SkipTest("no display")

        try:
            app = gui.LauncherApp(root)
            app._invite_ps2_setup_guide = False
            app.saved = {
                "firewall_ok": ["legacy-stale-fp"],
                "firewall_ok_v2": ["verified-v2-fp"],
            }
            app._restore()
            self.assertEqual(app._firewall_ok, {"verified-v2-fp"})

            written = {}
            with mock.patch.object(gui.config, "save",
                                   side_effect=lambda d: (written.update(d), True)[1]):
                self.assertTrue(app._save())
            self.assertEqual(written.get("firewall_ok_v2"), ["verified-v2-fp"])
            self.assertNotIn("firewall_ok", written)
        finally:
            app._shutting_down = True
            root.destroy()

    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell runtime check")
    def test_get_fw_rule_or_null_runtime_behavior(self):
        helper = "\n".join(windows_setup._PS_GET_FW_RULE_OR_NULL)
        missing_script = "\n".join([
            "$ErrorActionPreference = 'Stop'",
            helper,
            "$fw = New-Object -ComObject HNetCfg.FwPolicy2",
            "$r = Get-FwRuleOrNull $fw 'PS2 Servers - NonExistent_Test_Rule_XYZ'",
            "if ($null -ne $r) { exit 2 }",
            "Write-Output 'MISSING_OK'",
        ])
        res = subprocess.run(
            [windows_setup._powershell_executable(), "-NoProfile", "-NonInteractive",
             "-Command", missing_script],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)
        self.assertIn("MISSING_OK", res.stdout)

        denied_script = "\n".join([
            "$ErrorActionPreference = 'Stop'",
            helper,
            "$fakeRules = New-Object PSObject",
            "$fakeRules | Add-Member -MemberType ScriptMethod -Name Item -Value { param($n) throw (New-Object System.UnauthorizedAccessException 'denied') }",
            "$fakeFw = New-Object PSObject -Property @{ Rules = $fakeRules }",
            "$null = Get-FwRuleOrNull $fakeFw 'PS2 Servers - App'",
            "Write-Output 'SHOULD_NOT_REACH'",
        ])
        res_denied = subprocess.run(
            [windows_setup._powershell_executable(), "-NoProfile", "-NonInteractive",
             "-Command", denied_script],
            capture_output=True, text=True, timeout=30,
        )
        self.assertNotEqual(res_denied.returncode, 0)
        self.assertNotIn("SHOULD_NOT_REACH", res_denied.stdout)

    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell runtime check")
    def test_profile_query_error_does_not_emit_firewall_off(self):
        script = "\n".join([
            "$ErrorActionPreference = 'Stop'",
            "$fw = New-Object PSObject -Property @{ CurrentProfileTypes = 2; LocalPolicyModifyState = 0 }",
            "$fw | Add-Member -MemberType ScriptMethod -Name FirewallEnabled -Value { param($p) throw (New-Object System.Runtime.InteropServices.COMException 'rpc failed') }",
            "$activeProfiles = $fw.CurrentProfileTypes",
            "if (-not $activeProfiles) { $activeProfiles = 7 }",
            "$fwEnabled = ($fw.LocalPolicyModifyState -ne 0)",
            "if (-not $fwEnabled) {",
            "  foreach ($p in @(1, 2, 4)) {",
            "    if (($activeProfiles -band $p) -and $fw.FirewallEnabled($p)) { $fwEnabled = $true }",
            "  }",
            "}",
            "if (-not $fwEnabled) { Write-Output 'FIREWALL_OFF' }",
        ])
        res = subprocess.run(
            [windows_setup._powershell_executable(), "-NoProfile", "-NonInteractive",
             "-Command", script],
            capture_output=True, text=True, timeout=30,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertNotIn("FIREWALL_OFF", res.stdout)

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
