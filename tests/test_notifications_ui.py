"""Tests for notifications, redacted reports, Autonomy UI page and upgraded Memory UI."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from deskrelay.core import memory
from deskrelay.core.credentials import UnavailableCredentialStore
from deskrelay.core.store import Store
from deskrelay.services.notifications import (
    NotificationEvent,
    NotificationService,
    build_execution_report,
)
from deskrelay.ui.memory import MemoryDialog
from deskrelay.ui.restart import details as restart_details
from deskrelay.ui.window import Window


class NotificationsAndUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = Store(self.root)
        self.addCleanup(self.store.db.close)
        self.desktop = Mock(unavailable="")
        self.desktop.enabled.return_value = False
        self.desktop.scan.return_value = []

    def test_notification_secret_isolation_and_redaction(self):
        received = []
        creds = UnavailableCredentialStore("no keyring")
        svc = NotificationService(
            self.store, credentials=creds, local_callback=lambda t, m: received.append((t, m))
        )
        with self.assertRaises(ValueError):
            svc.save_prefs({"telegram_bot_token": "never-in-sqlite"})
        svc.notify(
            NotificationEvent.TASK_COMPLETED,
            "DeskRelay",
            "Finished with sk-1234567890abcdef1234",
        )
        self.assertEqual(len(received), 1)
        self.assertNotIn("sk-1234567890abcdef1234", received[0][1])

    def test_external_notification_mocked_https(self):
        creds = Mock()
        creds.get_secret.return_value = "bot-token-123"
        svc = NotificationService(self.store, credentials=creds, local_callback=lambda t, m: None)
        svc.save_prefs({"telegram_enabled": True, "telegram_chat_id": "42"})
        with patch("deskrelay.services.notifications._http_post_json", return_value=True) as post:
            res = svc.notify(NotificationEvent.WORKFLOW_COMPLETED, "DeskRelay", "Done")
            self.assertTrue(res["telegram"])
            post.assert_called_once()

    def test_autonomy_page_navigation_and_language_switch(self):
        w = Window(self.store, self.desktop)
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.hide)
        w.goto(4)
        self.assertEqual(w.stack.currentIndex(), 4)
        self.assertTrue(w.nav[4].text().endswith("Autonomy"))
        self.assertTrue(w.nav[3].text().endswith("Settings"))
        w.language.setCurrentIndex(w.language.findData("tr"))
        self.assertTrue(w.nav[4].text().endswith("Otonomi"))
        w.goto(0)
        self.assertEqual(w.stack.currentIndex(), 0)

    def test_memory_ui_hides_raw_json_as_primary_view(self):
        memory.save(
            self.store,
            {
                "project": str(self.root),
                "name": "Demo",
                "agent": "Codex",
                "reference": "thread-42",
                "done": "part 1",
                "current": "at midpoint",
                "next": "finish",
                "issues": "",
            },
            resume_argv=[sys.executable, "resume", "thread-42"],
        )
        w = Window(self.store, self.desktop)
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.hide)
        dlg = MemoryDialog(w.home)
        self.addCleanup(dlg.deleteLater)
        html = dlg.body.toHtml()
        self.assertIn("Codex", html)
        self.assertIn("thread-42", html)
        self.assertNotIn(f'["{sys.executable}"', html)
        self.assertTrue(dlg.tech_view.isHidden())
        dlg.toggle_tech()
        self.assertFalse(dlg.tech_view.isHidden())

        readable = restart_details({"argv": [sys.executable, "resume", "thread-42"], "cwd": str(self.root)})
        self.assertIn("resume thread-42", readable)
        self.assertNotIn("[", readable)

    def test_execution_report_redacts_commands(self):
        from deskrelay.core.autonomy import validate_spec
        from deskrelay.services.lifecycle import ContinuationManager

        cp = memory.save_v2(
            self.store,
            {
                "project_path": str(self.root),
                "agent_name": "Codex",
                "session_id": "rep-1",
                "objective": "obj",
                "next_action": "nxt",
            },
        )
        spec = validate_spec(
            {
                "agent_name": "Codex",
                "session_id": "rep-1",
                "argv": [sys.executable, "--token", "topsecret", "-V"],
                "project_dir": str(self.root),
            }
        )
        prop_id = memory.attach_proposal(self.store, cp["checkpoint_id"], spec)
        run = ContinuationManager(self.store).create_run(prop_id)
        report = build_execution_report(self.store, run_id=run["id"])
        self.assertNotIn("topsecret", str(report))
