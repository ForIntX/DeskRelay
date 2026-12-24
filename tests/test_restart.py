"""All power requests here are intercepted. Only a harmless test process runs."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from deskrelay.core.store import Store
from deskrelay.platforms.linux import Linux
from deskrelay.platforms.macos import Mac
from deskrelay.platforms.windows import Windows
from deskrelay.services import restart
from deskrelay.services.actions import finish
from deskrelay.ui.restart import Continuation
from deskrelay.ui.window import Window


class Restarts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = Store(self.root)
        self.addCleanup(self.db.db.close)
        self.desktop = Mock(unavailable="")
        self.desktop.enabled.return_value = True
        self.desktop.scan.return_value = []
        self.task = restart.command([sys.executable, "-c", "open('ok','a').write('1')"], self.root)

    def test_platforms_never_force(self):
        with patch("subprocess.run") as run:
            for platform in (Windows(), Linux(), Mac()):
                platform.power("restart")
                self.assertTrue(run.call_args.kwargs["check"])
            self.assertEqual(run.call_args_list[0].args[0][1:], ["/r", "/t", "0"])
            self.assertIn("--check-inhibitors=yes", run.call_args_list[1].args[0])
            self.assertEqual(run.call_args_list[1].args[0][-1], "reboot")
            self.assertTrue(run.call_args_list[2].args[0][-1].endswith("to restart"))

    def test_preview_disabled_startup_and_denial(self):
        finish(self.db, self.desktop, "job", "restart", True, self.task)
        self.assertFalse(self.db.get("restart_once"))
        self.desktop.enabled.return_value = False
        with self.assertRaises(RuntimeError):
            finish(self.db, self.desktop, "job", "restart", False, self.task)
        self.desktop.power.assert_not_called()
        self.desktop.enabled.return_value = True
        self.desktop.power.side_effect = PermissionError()
        with self.assertRaises(PermissionError):
            finish(self.db, self.desktop, "job", "restart", False, self.task)
        self.assertFalse(self.db.get("restart_once"))

    def test_restart_only_and_other_actions(self):
        finish(self.db, self.desktop, "job", "restart", False)
        self.desktop.power.assert_called_once_with("restart")
        finish(self.db, self.desktop, "job", "notify", False, self.task)
        self.assertIsNone(self.db.get("restart_once"))

    def pending(self):
        self.db.save(restart_once={"task": self.task, "boot": 100, "requested": 500})

    def test_durable_restart_and_real_child_once(self):
        with patch.object(restart, "boot_id", return_value=100):
            finish(self.db, self.desktop, "job", "restart", False, self.task)
        self.desktop.power.assert_called_once_with("restart")
        other = Store(self.root)
        self.addCleanup(other.db.close)
        when = other.get("restart_once")["requested"] + 30
        other.recover()
        other.begin("new")
        with (
            patch.object(restart, "boot_id", return_value=when),
            patch("psutil.boot_time", return_value=when),
        ):
            child = restart.resume(other, True)
            self.assertIsNone(restart.resume(self.db, True))
        self.assertEqual(child.wait(timeout=10), 0)
        other.save(monitoring="another job")
        self.assertTrue(restart.outcome(other, child))
        self.assertEqual(other.get("monitoring"), "another job")
        self.assertEqual((self.root / "ok").read_text(), "1")
        self.assertNotIn("write", str(other.history()))

    def test_fail_closed_and_dont_retry(self):
        with patch("subprocess.Popen", side_effect=OSError()) as launch:
            for boot, login in [(100, True), (510, False), (1200, True), (300, True)]:
                self.pending()
                with (
                    patch.object(restart, "boot_id", return_value=boot),
                    patch("psutil.boot_time", return_value=boot),
                ):
                    self.assertIsNone(restart.resume(self.db, login))
                    self.assertIsNone(self.db.get("restart_once"))
            launch.assert_not_called()
            self.pending()
            with (
                patch.object(restart, "boot_id", return_value=510),
                patch("psutil.boot_time", return_value=510),
            ):
                self.assertIsNone(restart.resume(self.db, True))
                self.assertIsNone(restart.resume(self.db, True))
            launch.assert_called_once()

    def test_cli_requires_current_monitor_and_exact_name(self):
        self.db.save(restart_saved={"tests": self.task}, monitoring="download")
        args = ["--after-restart", "tests"]
        self.assertFalse(restart.submit(self.db, args))
        job = restart.Handoff(self.db)
        self.assertFalse(restart.submit(self.db, args + ["extra"]))
        self.assertFalse(restart.submit(self.db, ["--after-restart", "unknown"]))
        self.assertIsNone(job.poll())
        self.assertTrue(restart.submit(self.db, args))
        self.assertFalse(restart.submit(self.db, args))
        self.assertEqual(job.poll(), 0)
        self.assertEqual(job.task, self.task)
        self.assertFalse(restart.submit(self.db, args))
        restart.Handoff(self.db)
        self.db.recover()
        self.assertFalse(restart.submit(self.db, args))

    def test_missing_program_and_nonprintable_arguments(self):
        for args in [[], ["missing-dr-program"], [sys.executable, "\nmalformed"]]:
            with self.assertRaises(ValueError):
                restart.command(args, self.root)

    def mock_command(self):
        class TestCommand:
            poll = Mock()
            output = Mock()

            def __init__(self, args, directory):
                pass

        return patch("deskrelay.ui.monitor.JobCommand", TestCommand)

    def setup_monitor(self):
        self.app = QApplication.instance() or QApplication([])
        self.window = Window(self.db, self.desktop)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)
        self.window.alert = Mock()
        self.window.show()
        self.window.goto(1)
        m = self.window.monitor
        m.review = Mock(return_value=True)
        m.delay.setValue(0)
        m.preview.setChecked(False)
        m.action.group.buttons()[-1].click()
        self.assertEqual(m.action.key, "restart")
        self.assertTrue(m.after.isVisible())
        m.wait_for_task = True
        m.sources.tabs.setCurrentIndex(3)
        m.cmd.setText(f'"{sys.executable}" -c "pass"')
        m.add()
        return m

    def test_save_and_revoke(self):
        m = self.setup_monitor()
        dialog = Continuation(m)
        dialog.mode.setCurrentIndex(1)
        dialog.line.setText(m.cmd.text())
        dialog.name.setText("tests")
        dialog.approve()
        self.assertEqual(self.db.get("restart_saved")["tests"]["argv"][1:], ["-c", "pass"])
        dialog.revoke()
        self.assertEqual(self.db.get("restart_saved"), {})
        dialog.deleteLater()

    def test_user_approval_required_even_when_job_complete(self):
        m = self.setup_monitor()
        with self.mock_command() as job:
            job.poll.return_value = 0
            m.arm()
            self.assertIsNone(m.timer.deadline)
            self.assertTrue(
                restart.submit(self.db, ["--request-after-restart", sys.executable, "-V"])
            )
            m.tick()
            self.assertIsNotNone(m.proposal)
            m.tick()
            self.desktop.power.assert_not_called()
            m.proposal.accept()
            m.tick()
            m.tick()
        self.desktop.power.assert_called_once_with("restart")
        self.assertEqual(self.db.get("restart_once")["task"]["argv"][-1], "-V")
        self.assertFalse(m.wait_for_task)
        self.assertIsNone(m.continuation)

    def test_command_rejection_cancels_restart(self):
        m = self.setup_monitor()
        with self.mock_command() as job:
            job.poll.return_value = 0
            m.arm()
            self.assertTrue(
                restart.submit(self.db, ["--request-after-restart", sys.executable, "-V"])
            )
            m.tick()
            m.proposal.reject()
            m.tick()
        self.desktop.power.assert_not_called()
        self.assertIsNone(m.timer)
        self.assertIsNone(self.db.get("restart_once"))

    def test_named_command_waits_for_success_and_honors_cancel(self):
        m = self.setup_monitor()
        self.db.save(restart_saved={"tests": self.task})
        with self.mock_command() as job:
            job.poll.return_value = None
            m.arm()
            self.assertTrue(restart.submit(self.db, ["--after-restart", "tests"]))
            m.tick()
            self.assertEqual(m.continuation, self.task)
            self.assertIsNone(m.proposal)
            job.poll.return_value = 0
            m.timer.delay = 15
            m.tick()
            m.postpone()
            self.assertGreater(m.timer.span, 300)
            m.cancel()
        self.desktop.power.assert_not_called()
        self.assertIsNone(self.db.get("restart_once"))
        self.assertFalse(restart.submit(self.db, ["--after-restart", "tests"]))

    def test_failed_download_no_restart(self):
        m = self.setup_monitor()
        with self.mock_command() as job:
            job.poll.side_effect = RuntimeError("download failed")
            m.arm()
        self.desktop.power.assert_not_called()
        self.assertIsNone(m.timer)
        self.assertIsNone(self.db.get("restart_inbox"))

    def test_grant_is_local_to_one_run_and_bound_to_the_reviewed_proposal(self):
        self.db.save(monitoring="job")
        args = ["--request-after-restart", sys.executable, "-V"]
        first = restart.Handoff(self.db, full_access=True)
        key = first.run_key
        with patch.dict(os.environ, DESKRELAY_RUN_KEY=key):
            self.assertFalse(restart.submit(self.db, args + [key]))
            self.assertTrue(restart.submit(self.db, args))
            inbox = self.db.get("restart_inbox")
            self.assertNotIn(key, str(inbox))
            self.assertEqual(first.poll(), 0)
            self.assertIsNone(first.run_key)
            self.assertIsNone(first.proposal)
            self.assertFalse(restart.submit(self.db, args))

            second = restart.Handoff(self.db, full_access=True)
            self.assertTrue(restart.submit(self.db, args))
            self.assertIsNone(second.poll())
            self.assertIsNotNone(second.proposal)

        third = restart.Handoff(self.db, full_access=True)
        with patch.dict(os.environ, DESKRELAY_RUN_KEY=third.run_key):
            self.assertTrue(restart.submit(self.db, args))
        inbox = self.db.get("restart_inbox")
        inbox["proposal"]["task"]["argv"][-1] = "--help"
        self.db.save(restart_inbox=inbox)
        self.assertIsNone(third.poll())
        self.assertIsNone(third.task)
        self.assertIsNotNone(third.proposal)

    def test_switch_not_persisted_and_review_only_for_real_wait_mode(self):
        from deskrelay.ui.action_review import Review

        self.db.save(full_access=True)
        m = self.setup_monitor()
        access = self.window.options["full_access"]
        self.assertFalse(access.isChecked())
        access.click()
        for wait, preview in [(True, True), (False, False), (True, False)]:
            m.wait_for_task = wait
            m.preview.setChecked(preview)
            dialog = Review(m, True)
            if wait and not preview:
                self.assertIsNone(dialog.delegate.currentData())
                self.assertEqual(dialog.delegate.itemData(1), 0)
            else:
                self.assertIsNone(dialog.delegate)
            dialog.deleteLater()
        with self.mock_command() as job:
            job.poll.return_value = None
            m.arm()
            self.assertTrue(m.handoff.run_key)
            self.assertFalse(access.isEnabled())
            m.cancel()
        self.assertIsNone(m.handoff)
        self.assertIsNone(self.db.get("restart_inbox"))
        self.assertTrue(access.isEnabled())
        self.assertFalse(access.isChecked())
        self.desktop.power.assert_not_called()

    def test_manual_key_cleared_on_cancel_and_unknown_tool_still_asks(self):
        from PySide6.QtWidgets import QMessageBox

        m = self.setup_monitor()
        self.window.options["full_access"].click()
        clipboard = Mock()
        with (
            self.mock_command() as job,
            patch("deskrelay.ui.monitor.QApplication.clipboard", return_value=clipboard),
            patch.object(QMessageBox, "question", return_value=QMessageBox.Yes),
            patch.dict(os.environ, DESKRELAY_RUN_KEY=""),
        ):
            job.poll.return_value = 0
            m.arm()
            key = m.handoff.run_key
            self.assertTrue(m.after.isEnabled())
            m.configure_restart()
            clipboard.setText.assert_called_once_with(key)
            clipboard.text.return_value = key
            self.assertTrue(
                restart.submit(self.db, ["--request-after-restart", sys.executable, "-V"])
            )
            m.tick()
            self.assertIsNotNone(m.proposal)
            self.assertFalse(m.after.isEnabled())
            clipboard.clear.assert_called_once()
            m.proposal.reject()
        self.assertIsNone(self.db.get("restart_once"))
        self.assertFalse(m.full_access)
        self.desktop.power.assert_not_called()
