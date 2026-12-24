"""Real commands and SQLite, with all power requests intercepted."""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog

from deskrelay import main
from deskrelay.core.store import Store
from deskrelay.services import restart
from deskrelay.services.chain import Chain
from deskrelay.ui.chain import ChainDialog
from deskrelay.ui.window import Window


class ChainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="deskrelay chain ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = Store(self.root)
        self.addCleanup(self.db.db.close)
        self.db.save(migrated=True, session="old", test_notice=False, language="en")
        self.desktop = Mock(unavailable="")
        self.desktop.enabled.return_value = True
        self.desktop.session.return_value = "next"
        self.desktop.scan.return_value = []
        self.window = Window(self.db, self.desktop)
        self.window.alert = Mock()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)
        self.m = self.window.monitor
        self.addCleanup(self.m.cancel)
        self.trace = self.root / "trace"
        # Each step verifies the preceding effects before appending its own marker.
        (self.root / "step.py").write_text(
            "from pathlib import Path\n"
            "import sys, time\n"
            "p = Path('trace')\n"
            "prior = p.read_text() if p.exists() else ''\n"
            "if prior != sys.argv[1]: raise SystemExit(5)\n"
            "time.sleep(0.08)\n"
            "p.write_text(prior + sys.argv[2])\n"
            "raise SystemExit(int(sys.argv[3]))\n",
            encoding="utf-8",
        )
        self.tasks = tuple(self.step("abcd"[:i], letter) for i, letter in enumerate("abcd"))

    def step(self, before, letter, code=0):
        return restart.command([sys.executable, "step.py", before, letter, str(code)], self.root)

    def drain(self, until_countdown=False):
        end = time.monotonic() + 10
        while self.m.timer and time.monotonic() < end:
            self.m.tick()
            if until_countdown and self.m.timer and self.m.timer.deadline is not None:
                return
            time.sleep(0.02)
        self.assertIsNone(self.m.timer, self.m.progress.text())

    def test_order_countdown_snooze_cancel(self):
        m = self.m
        m.start_chain(Chain(self.tasks, "shutdown", True, 30), False)
        self.assertIsNone(m.jobs[1].command)
        self.assertIn("Queued", m.items.item(1).text())
        self.drain(until_countdown=True)
        self.assertEqual(self.trace.read_text(), "abcd")
        deadline = m.timer.deadline
        m.postpone()
        self.assertGreater(m.timer.deadline, deadline)
        m.cancel()
        m.tick()
        self.desktop.power.assert_not_called()
        self.assertIsNone(self.db.get("monitoring"))
        self.assertEqual(len(self.db.history()), 4)
        self.assertNotIn("step.py", str(self.db.history()))

    def test_cancel_leaves_only_inflight_process(self):
        self.m.start_chain(Chain(self.tasks, "shutdown", True, 0, split=2), False)
        first = self.m.jobs[0].command.process
        self.m.cancel()
        first.wait(timeout=10)
        self.m.tick()
        self.assertEqual(self.trace.read_text(), "a")
        self.assertFalse(self.db.get("restart_once"))
        self.desktop.power.assert_not_called()

    def test_failure_prevents_remaining_steps_and_restart(self):
        tasks = (self.tasks[0], self.step("a", "b", 7), *self.tasks[2:])
        self.m.start_chain(Chain(tasks, "shutdown", False, 0, split=3), False)
        self.drain()
        self.assertEqual(self.trace.read_text(), "ab")
        self.assertFalse(self.db.get("restart_once"))
        self.assertEqual(self.db.history()[0][2], "İşlem başarısız")
        self.assertIn("2/4", self.db.history()[0][1])
        self.window.alert.assert_not_called()
        self.desktop.power.assert_not_called()

    def test_test_mode_stops_at_reboot_boundary(self):
        self.desktop.enabled.return_value = False
        self.m.start_chain(Chain(self.tasks, "shutdown", True, 0, split=2), True)
        self.assertIn("Will skip", self.m.items.item(2).text())
        self.drain()
        self.assertEqual(self.trace.read_text(), "ab")
        self.assertFalse(self.db.get("restart_once"))
        self.desktop.power.assert_not_called()

    def schedule(self, tasks):
        self.m.start_chain(Chain(tasks, "shutdown", True, 0, split=2), False)
        self.drain()
        self.desktop.power.assert_called_once_with("restart")
        self.assertEqual(self.trace.read_text(), "ab")
        pending = self.db.get("restart_once")
        self.assertEqual(pending["task"]["chain"]["steps"], list(tasks[2:]))
        self.assertTrue(self.m.preview.isChecked())
        return pending["requested"] + 20

    def boot(self, when):
        fake = "fixture-boot" if sys.platform == "linux" else when
        with (
            patch.object(restart, "boot_id", return_value=fake),
            patch("psutil.boot_time", return_value=when),
        ):
            restart.resume(self.db, True, start_chain=self.m.resume_chain)
        self.assertIsNone(self.db.get("restart_once"))

    def test_resume_failure_stops_and_notifies(self):
        when = self.schedule((*self.tasks[:2], self.step("ab", "c", 9), self.tasks[3]))
        self.window.alert.reset_mock()
        self.boot(when)
        self.drain()
        self.assertEqual(self.trace.read_text(), "abc")
        self.window.alert.assert_called_once()
        self.assertIn("3/4", self.window.alert.call_args.args[0])
        self.desktop.power.assert_called_once_with("restart")
        self.assertTrue(self.m.preview.isChecked())

    def test_login_once_and_final_action_only_after_last_step(self):
        when = self.schedule(self.tasks)
        fake = "fixture-boot" if sys.platform == "linux" else when
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(self.app.quit)
        timer.start(10000)
        try:
            with (
                patch.object(main, "desktop", return_value=self.desktop),
                patch.object(restart, "boot_id", return_value=fake),
                patch("psutil.boot_time", return_value=when),
                patch.object(sys, "argv", ["DeskRelay", "--login"]),
                patch.object(Window, "alert", side_effect=lambda message: self.app.quit()),
            ):
                self.assertEqual(main.run(self.app, self.root), 0)
        finally:
            timer.stop()
        self.assertEqual(self.trace.read_text(), "abcd")
        self.boot(when)
        self.assertIsNone(self.m.timer)
        self.assertEqual(self.desktop.power.call_args_list, [call("restart"), call("shutdown")])
        self.assertEqual(self.db.history()[0][2], "Kapatma isteği")

    def test_power_rejection_clears_tail(self):
        self.desktop.power.side_effect = PermissionError()
        self.m.start_chain(Chain(self.tasks, "lock", True, 0, split=1), False)
        self.drain()
        self.assertFalse(self.db.get("restart_once"))
        self.assertEqual(self.trace.read_text(), "a")
        self.desktop.power.assert_called_once_with("restart")

    def test_disabling_login_during_run_blocks_reboot(self):
        self.m.start_chain(Chain(self.tasks, "lock", True, 0, split=2), False)
        self.desktop.enabled.return_value = False
        self.drain()
        self.assertFalse(self.db.get("restart_once"))
        self.desktop.power.assert_not_called()

    def test_unverified_boot_never_retries(self):
        when = self.schedule(self.tasks)
        restart.resume(self.db, True, start_chain=self.m.resume_chain)
        self.boot(when)
        self.assertEqual(self.trace.read_text(), "ab")
        self.desktop.power.assert_called_once_with("restart")

    def test_invalid_continuation_is_consumed_without_execution(self):
        when = self.schedule(self.tasks)
        pending = self.db.get("restart_once")
        pending["task"]["chain"]["success"] = "restart"
        self.db.save(restart_once=pending)
        self.boot(when)
        self.assertEqual(self.db.history()[0][2], "Açılış komutu başlatılamadı")
        self.assertEqual(self.trace.read_text(), "ab")
        self.desktop.power.assert_called_once_with("restart")

    def test_dialog_reorders_and_requires_login_for_split(self):
        self.m.preview.setChecked(False)
        dialog = ChainDialog(self.m, self.tasks)
        self.addCleanup(dialog.deleteLater)
        dialog.move(1)
        self.assertEqual(dialog.tasks[0], self.tasks[1])
        dialog.split.setCurrentIndex(2)
        dialog.success.setCurrentIndex(dialog.success.findData("shutdown"))
        dialog.failure.setCurrentIndex(1)
        self.assertIn("Shut down", dialog.summary.text())
        self.desktop.enabled.return_value = False
        dialog.confirm()
        self.assertIsNone(dialog.plan)
        self.desktop.enabled.return_value = True
        dialog.confirm()
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertEqual(dialog.plan.split, 2)
        self.assertFalse(dialog.plan.notify_failure)
        self.assertEqual(dialog.plan.steps[0], self.tasks[1])
        self.desktop.power.assert_not_called()

    def test_review_rejection_preserves_queue_and_blocks_launch(self):
        self.window.show()
        self.window.goto(1)
        m = self.m
        m.sources.tabs.setCurrentIndex(3)
        self.assertTrue(m.chain_button.isVisible())
        for arg in ("-V", "--help"):
            m.cmd.setText(f'"{sys.executable}" {arg}')
            m.add()
        with patch.object(ChainDialog, "exec", return_value=QDialog.Rejected) as review:
            m.configure_chain()
            review.assert_called_once()
        self.assertEqual(len(m.queue), 2)
        self.assertIsNone(m.timer)
        self.desktop.power.assert_not_called()
