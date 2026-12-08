"""Exercise startup update UI without a display, network, or installer."""
import unittest
from types import SimpleNamespace
from unittest import mock

from launcher import gui


class StartupUpdateTests(unittest.TestCase):
    def setUp(self):
        self.app = gui.LauncherApp.__new__(gui.LauncherApp)
        self.app._shutting_down = False
        self.app.startup_update_var = mock.Mock()
        self.app.startup_update_var.get.return_value = True
        self.app.root = mock.Mock()
        self.app._append_log = mock.Mock()
        self.app._confirm_app_shutdown = mock.Mock(return_value=True)
        self.app._download_update = mock.Mock()
        self.app._open_url = mock.Mock()
        self.release = {"tag": "v99.0.0", "assets": {}}
        self.install = object()

        def patch(obj, name, **kwargs):
            p = mock.patch.object(obj, name, **kwargs)
            self.addCleanup(p.stop)
            return p.start()

        self.detect = patch(gui.self_update, "detect_install", return_value=self.install)
        self.fetch = patch(gui.self_update, "fetch_latest", return_value=self.release)
        self.newer = patch(gui.self_update, "is_newer", return_value=True)
        self.ask = patch(gui.messagebox, "askyesno", return_value=False)
        self.info = patch(gui.messagebox, "showinfo")
        self.error = patch(gui.messagebox, "showerror")
        self.thread = patch(gui.threading, "Thread", side_effect=lambda **kw:
                            SimpleNamespace(start=kw["target"]))

    def finish(self):
        self.app.root.after.call_args.args[1]()

    def test_startup_opt_out_and_shutdown(self):
        self.app.startup_update_var.get.return_value = False
        self.app._check_updates_on_startup()
        self.app.startup_update_var.get.return_value = True
        self.app._shutting_down = True
        self.app._check_updates_on_startup()
        self.fetch.assert_not_called()

    def test_unsupported_install_stays_quiet(self):
        self.detect.return_value = None
        self.app._check_updates_on_startup()
        self.fetch.assert_not_called()
        self.ask.assert_not_called()

    def test_current_version_is_quiet_and_manual_still_reports(self):
        self.newer.return_value = False
        self.app._check_updates_on_startup()
        self.finish()
        self.info.assert_not_called()
        self.assertFalse(self.app._update_busy)
        self.app.check_for_updates()
        self.finish()
        self.info.assert_called_once()

    def test_offline_startup_logs_but_manual_reports(self):
        self.fetch.side_effect = gui.self_update.UpdateError("offline")
        self.app._check_updates_on_startup()
        self.finish()
        self.error.assert_not_called()
        self.app._append_log.assert_called_once()
        self.assertFalse(self.app._update_busy)
        self.app.check_for_updates()
        self.finish()
        self.error.assert_called_once()

    def test_available_update_requires_explicit_approval(self):
        self.app._check_updates_on_startup()
        self.app.check_for_updates()  # no overlapping checks
        self.fetch.assert_called_once()
        self.finish()
        self.assertEqual(self.ask.call_args.kwargs["default"], "no")
        self.app._download_update.assert_not_called()
        self.assertFalse(self.app._update_busy)

    def test_overlapping_manual_check_reports_busy_without_another_fetch(self):
        self.newer.return_value = False
        self.app._check_updates_on_startup()
        self.app.check_for_updates()
        self.info.assert_called_once_with(
            "Check for updates",
            "An update check or installation is already in progress.",
            parent=self.app.root)
        self.app.check_for_updates(automatic=True)
        self.fetch.assert_called_once()
        self.finish()
        self.info.assert_called_once()
        self.assertFalse(self.app._update_busy)

    def test_busy_check_during_shutdown_stays_quiet(self):
        self.app._update_busy = True
        self.app._shutting_down = True
        self.app.check_for_updates()
        self.info.assert_not_called()
        self.fetch.assert_not_called()

    def test_existing_shutdown_confirmation_is_preserved(self):
        self.ask.return_value = True
        self.app._confirm_app_shutdown.return_value = False
        self.app._check_updates_on_startup()
        self.finish()
        self.app._confirm_app_shutdown.assert_called_once()
        self.app._download_update.assert_not_called()
        self.assertFalse(self.app._update_busy)

    def test_approved_update_uses_existing_installer(self):
        self.ask.return_value = True
        self.app._check_updates_on_startup()
        self.finish()
        self.app._download_update.assert_called_once_with(self.install, self.release)

    def test_shutdown_during_check_does_not_show_dialog(self):
        self.app._check_updates_on_startup()
        self.app._shutting_down = True
        self.finish()
        self.ask.assert_not_called()
        self.app._download_update.assert_not_called()


if __name__ == "__main__":
    unittest.main()
