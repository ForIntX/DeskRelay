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

    def test_safe_demo_and_copy_mcp_config(self):
        import json

        clipboard = Mock()
        w = Window(self.store, self.desktop)
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.hide)
        w.autonomy.live_timer.stop()
        with (
            patch("deskrelay.ui.autonomy.QMessageBox.information"),
            patch("deskrelay.ui.autonomy.QApplication.clipboard", return_value=clipboard),
        ):
            w.autonomy.create_safe_demo()
            w.autonomy.copy_mcp_config()
        self.assertEqual(len(memory.list_checkpoints(self.store)), 1)
        self.assertEqual(len(w.autonomy.manager.list_runs()), 1)
        self.assertEqual(len(w.autonomy.workflows.workflow_history()), 1)
        self.desktop.power.assert_not_called()
        snippet = json.loads(clipboard.setText.call_args.args[0])
        self.assertIn("--mcp", snippet["mcpServers"]["deskrelay"]["args"])
        self.assertEqual(
            snippet["mcpServers"]["deskrelay"]["env"]["DESKRELAY_AGENT_TOKEN"],
            "<DESKRELAY_AGENT_TOKEN>",
        )

    def test_modify_proposal_invalidates_prior_approval(self):
        from deskrelay.core.autonomy import validate_spec

        cp = memory.save_v2(
            self.store,
            {
                "project_path": str(self.root),
                "agent_name": "Codex",
                "session_id": "mod-1",
                "objective": "obj",
                "next_action": "nxt",
            },
        )
        spec1 = validate_spec(
            {
                "agent_name": "Codex",
                "session_id": "mod-1",
                "argv": [sys.executable, "-V"],
                "project_dir": str(self.root),
            }
        )
        prop_id = memory.attach_proposal(self.store, cp["checkpoint_id"], spec1)
        w = Window(self.store, self.desktop)
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.hide)
        w.autonomy.live_timer.stop()
        old_run = w.autonomy.manager.create_run(prop_id)
        w.autonomy.manager.approve_run(old_run["id"])

        spec2 = validate_spec(
            {
                "agent_name": "Codex",
                "session_id": "mod-1",
                "argv": [sys.executable, "-c", "print('modified')"],
                "project_dir": str(self.root),
            }
        )
        new_run = w.autonomy.modify_proposal_and_requeue(prop_id, spec2)
        self.assertEqual(w.autonomy.manager.get_run(old_run["id"])["state"], "cancelled")
        self.assertEqual(new_run["state"], "waiting_for_approval")
        self.assertNotEqual(new_run["approval_digest"], old_run["approval_digest"])

    def test_event_checkboxes_workflows_and_live_poll(self):
        from deskrelay.core.autonomy import validate_spec

        w = Window(self.store, self.desktop)
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.hide)
        w.autonomy.live_timer.stop()
        w.alert = Mock()

        # Per-event notification checkbox persistence
        w.autonomy.event_checks["task_failed"].click()
        self.assertFalse(w.autonomy.notifier.prefs()["events"]["task_failed"])

        # Workflow panel lifecycle
        wf_id = w.autonomy.workflows.create_workflow(
            "UI Flow",
            self.root,
            {"steps": [{"key": "s1", "type": "command", "payload": {"argv": [sys.executable, "-V"], "cwd": str(self.root)}}]},
            max_restarts=0,
        )
        w.autonomy.workflows.start_workflow(wf_id)
        self.assertEqual(w.autonomy.workflows.get_workflow(wf_id)["status"], "running")
        w.autonomy.workflows.pause_workflow(wf_id)
        self.assertEqual(w.autonomy.workflows.get_workflow(wf_id)["status"], "paused")
        w.autonomy.workflows.resume_workflow(wf_id)
        self.assertEqual(w.autonomy.workflows.get_workflow(wf_id)["status"], "running")
        w.autonomy.workflows.cancel_workflow(wf_id)
        self.assertEqual(w.autonomy.workflows.get_workflow(wf_id)["status"], "cancelled")

        # Live GUI poll alerts on a new waiting_for_approval run
        cp = memory.save_v2(
            self.store,
            {
                "project_path": str(self.root),
                "agent_name": "Claude Code",
                "session_id": "live-1",
                "objective": "obj",
                "next_action": "nxt",
            },
        )
        spec = validate_spec(
            {
                "agent_name": "Claude Code",
                "session_id": "live-1",
                "argv": [sys.executable, "-V"],
                "project_dir": str(self.root),
            }
        )
        prop_id = memory.attach_proposal(self.store, cp["checkpoint_id"], spec)
        w.autonomy.manager.create_run(prop_id)
        w.alert.reset_mock()
        w.autonomy.poll_live()
        w.alert.assert_called_once()

    def test_memory_dialog_revoke_proposal(self):
        memory.save(
            self.store,
            {
                "project": str(self.root),
                "name": "RevokeDemo",
                "agent": "Codex",
                "reference": "rev-1",
                "done": "part 1",
                "current": "mid",
                "next": "end",
                "issues": "",
            },
            resume_argv=[sys.executable, "-V"],
        )
        w = Window(self.store, self.desktop)
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.hide)
        w.autonomy.live_timer.stop()
        dlg = MemoryDialog(w.home)
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(dlg.revoke_button.isEnabled())
        dlg.revoke_current_proposal()
        self.assertFalse(dlg.revoke_button.isEnabled())
        props = memory.list_proposals(self.store, checkpoint_id=dlg.current_checkpoint["id"])
        self.assertEqual(props[0]["status"], "revoked")
