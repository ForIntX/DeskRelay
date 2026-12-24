"""Tests for pre-flight checks, OS credential store abstraction and cross-platform background runners."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deskrelay.core.credentials import CredentialError, UnavailableCredentialStore
from deskrelay.core.store import Store
from deskrelay.platforms.background import LinuxBackground, MacBackground, WindowsBackground
from deskrelay.services.preflight import run_preflight
from deskrelay.services.runner import run_autonomous_runner


class PreflightAndBackgroundTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = Store(self.root)
        self.addCleanup(self.store.db.close)
        self.store.save(autonomy_enabled=True, test_mode=False)

    def _proposal(self, **overrides):
        base = {
            "id": 1,
            "executable": sys.executable,
            "argv": [sys.executable, "-V"],
            "project_path": str(self.root),
            "working_dir": str(self.root),
            "required_env": [],
            "required_files": [],
            "requires_desktop": False,
            "requires_network": False,
            "auth_check_argv": None,
        }
        base.update(overrides)
        return base

    def test_missing_executable_and_project_dir_fail(self):
        r1 = run_preflight(self.store, self._proposal(executable="/nonexistent/deskrelay-agent"))
        self.assertFalse(r1.ok)
        self.assertIn("Executable", r1.failure_reason)

        r2 = run_preflight(self.store, self._proposal(project_path=str(self.root / "missing")))
        self.assertFalse(r2.ok)
        self.assertIn("Project directory", r2.failure_reason)

    def test_missing_network_and_auth_and_env_wait(self):
        r_net = run_preflight(
            self.store,
            self._proposal(requires_network=True),
            network_probe=lambda: False,
        )
        self.assertFalse(r_net.ok)
        self.assertEqual(r_net.waiting_state, "waiting_for_dependencies")

        r_auth = run_preflight(
            self.store,
            self._proposal(auth_check_argv=[sys.executable, "-c", "raise SystemExit(1)"]),
        )
        self.assertFalse(r_auth.ok)
        self.assertEqual(r_auth.waiting_state, "waiting_for_dependencies")
        self.assertTrue(any(c.code == "auth_required" for c in r_auth.checks))

        r_env = run_preflight(self.store, self._proposal(required_env=["DESKRELAY_MISSING_VAR_XYZ"]))
        self.assertFalse(r_env.ok)
        self.assertEqual(r_env.waiting_state, "waiting_for_dependencies")

    def test_desktop_required_waits_for_user_session(self):
        r = run_preflight(
            self.store,
            self._proposal(requires_desktop=True),
            interactive_session=False,
            desktop_available=False,
        )
        self.assertFalse(r.ok)
        self.assertEqual(r.waiting_state, "waiting_for_user_session")

    def test_unavailable_credential_store_refuses_plaintext(self):
        creds = UnavailableCredentialStore("no keyring")
        self.assertFalse(creds.available()[0])
        with self.assertRaises(CredentialError):
            creds.set_secret("telegram_bot_token", "secret")

    def test_linux_unit_and_windows_task_xml(self):
        linux = LinuxBackground()
        unit = linux.render_unit(["/opt/DeskRelay/DeskRelay", "--autonomous-runner"])
        self.assertIn("ExecStart=", unit)
        self.assertIn("--autonomous-runner", unit)
        with patch.dict("os.environ", {"XDG_SESSION_TYPE": "wayland", "DISPLAY": ""}, clear=False):
            st = linux.status()
            self.assertEqual(st.session_type, "wayland")
            self.assertTrue(any("Wayland" in r for r in st.reasons))

        win = WindowsBackground()
        xml_logon = win.render_task_xml(pre_login=False, args=["C:\\DeskRelay.exe", "--autonomous-runner"])
        xml_boot = win.render_task_xml(pre_login=True, args=["C:\\DeskRelay.exe", "--autonomous-runner"])
        self.assertIn("InteractiveToken", xml_logon)
        self.assertIn("S4U", xml_boot)
        self.assertIn("LeastPrivilege", xml_boot)
        self.assertNotIn("Password", xml_boot)

        mac = MacBackground()
        self.assertFalse(mac.status().pre_login_supported)

    def test_headless_runner_respects_test_mode_and_exits_once(self):
        self.store.save(test_mode=True, autonomy_enabled=True)
        code = run_autonomous_runner(self.root, once=True, poll_interval=0.1)
        self.assertEqual(code, 0)
