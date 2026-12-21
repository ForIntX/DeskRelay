import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from deskrelay.core.store import Store
from deskrelay.ui.window import Window


class Widgets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Store(Path(tmp.name))
        self.addCleanup(self.db.db.close)
        self.desktop = Mock(unavailable="")
        self.desktop.enabled.return_value = False
        self.desktop.scan.return_value = [{"id": "test", "name": "Test"}]
        self.db.save(language="tr")
        self.window = Window(self.db, self.desktop)
        self.window.show()
        self.app.processEvents()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)

    def test_session_ui(self):
        home = self.window.home
        home.fields["done"].setPlainText("Bitti")
        self.assertEqual(self.db.get("done"), "Bitti")
        home.list.item(0).setCheckState(Qt.Unchecked)
        self.assertEqual(self.db.get("excluded"), ["test"])
        home.freeze()
        self.assertTrue(self.db.get("pinned"))
        for i in range(4):
            self.window.goto(i)
            self.assertEqual(self.window.stack.currentIndex(), i)

    def test_first_launch_english_and_saved_turkish(self):
        with tempfile.TemporaryDirectory() as root:
            db = Store(Path(root))
            try:
                window = Window(db, self.desktop)
                self.addCleanup(window.deleteLater)
                self.assertEqual(window.language.currentData(), "en")
                self.assertTrue(window.nav[3].text().endswith("Settings"))
                window.language.setCurrentIndex(window.language.findData("tr"))
                reopened = Window(db, self.desktop)
                self.addCleanup(reopened.deleteLater)
                self.assertEqual(reopened.language.currentData(), "tr")
                self.assertTrue(reopened.nav[3].text().endswith("Ayarlar"))
            finally:
                db.db.close()

    def test_startup_restore_uses_previous_only_once(self):
        from unittest.mock import patch

        apps = [{"id": "editor", "name": "Editor"}]
        self.db.begin("old")
        self.db.capture(apps)
        self.db.save(restore=True, excluded=["browser"])
        self.assertTrue(self.db.begin("new"))
        self.desktop.restore.return_value = (1, [])
        with patch("deskrelay.ui.window.QTimer.singleShot") as schedule:
            w = Window(self.db, self.desktop, login=True)
            self.addCleanup(w.deleteLater)
            callbacks = [call.args[-1] for call in schedule.call_args_list if call.args[0] == 2000]
            self.assertEqual(len(callbacks), 1)
            callbacks[0]()
            self.desktop.restore.assert_called_once_with(apps, {"browser"})
            self.assertFalse(self.db.begin("new"))
            self.assertEqual(self.db.get("previous")["apps"], apps)
            self.desktop.scan.return_value = []
            w.home.verify_launch(apps)
            self.assertIn("Editor", w.home.tip.text())

    def test_notification_fallback_and_log_folder(self):
        from unittest.mock import patch

        from deskrelay import diagnostics

        w = self.window
        with patch.object(w, "tray") as tray, patch("deskrelay.ui.window.sys.platform", "win32"):
            tray.showMessage.side_effect = OSError("unavailable")
            w.alert("message")
            self.assertEqual(w.monitor.progress.text(), "message")
        with patch("deskrelay.ui.window.QDesktopServices.openUrl", return_value=True) as opened:
            w.open_logs()
            self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), diagnostics.folder())

    def test_hidden_timer_fires_once_without_power(self):
        from unittest.mock import patch

        from PySide6.QtTest import QTest

        from deskrelay.services.discovery import Entry

        w = self.window
        m = w.monitor
        w.goto(1)
        m.delay.setValue(0)
        m.sources.display([Entry((1, 1), "demo", "1", "Çalışıyor", (1, 1))])
        m.sources.table.topLevelItem(0).setSelected(True)
        with patch.object(w, "alert"), patch("deskrelay.ui.monitor.ExistingProcess") as process:
            process.return_value.poll.side_effect = [None, 1]
            m.arm()
            w.hide()
            m.pulse.setInterval(20)
            for _ in range(100):
                QTest.qWait(20)
                if m.timer is None:
                    break
            self.assertIsNone(m.timer)
            self.assertEqual(len(self.db.history()), 1)
            self.assertEqual(self.db.history()[0][2], "Deneme tamamlandı")
            self.desktop.power.assert_not_called()

    def test_preview(self):
        monitor = self.window.monitor
        monitor.sources.tabs.setCurrentIndex(monitor.sources.tabs.count() - 1)
        monitor.cmd.setText(f'"{sys.executable}" -c "pass"')
        monitor.delay.setValue(0)
        monitor.action.group.buttons()[3].click()
        monitor.arm()
        if monitor.timer:
            monitor.jobs[0].process.wait(timeout=5)
            monitor.tick()
        self.assertEqual(self.db.history()[0][2], "Deneme tamamlandı")
        self.desktop.power.assert_not_called()

    def test_preview_notice_once_per_start_and_persistent_across_languages(self):
        from unittest.mock import patch

        from deskrelay.services.discovery import Entry

        w = self.window
        m = w.monitor
        w.goto(1)
        m.delay.setValue(10)
        with (
            patch.object(w, "alert") as alert,
            patch("deskrelay.ui.monitor.ExistingProcess") as job,
            patch.object(m, "review", return_value=True),
        ):
            job.return_value.poll.return_value = None
            for choice, expected in zip(
                m.action.group.buttons(),
                ("kapatılmayacak", "kilitlenmeyecek", "uykuya alınmayacak", "kapatılmayacak"),
            ):
                choice.click()
                m.sources.display([Entry((3, 1), "demo", "3", "Çalışıyor", (3, 1))])
                m.sources.table.topLevelItem(0).setSelected(True)
                m.arm()
                m.tick()
                m.arm()
                alert.assert_called_once_with(m.summary.text())
                self.assertIn(expected, m.summary.text())
                self.assertTrue(m.summary.isVisible())
                w.language.setCurrentIndex(w.language.findData("en"))
                self.assertIn("Test mode is on.", m.summary.text())
                if m.selected_action == "shutdown":
                    self.assertIn("will not shut down", m.summary.text())
                w.language.setCurrentIndex(w.language.findData("tr"))
                alert.assert_called_once()
                m.cancel()
                alert.reset_mock()
            m.preview.setChecked(False)
            m.sources.table.topLevelItem(0).setSelected(True)
            m.arm()
            self.assertIsNotNone(m.timer)
            alert.assert_not_called()
            m.cancel()
        self.desktop.power.assert_not_called()

    def test_queue(self):
        monitor = self.window.monitor
        monitor.sources.tabs.setCurrentIndex(monitor.sources.tabs.count() - 1)
        monitor.cmd.setText("example")
        monitor.add()
        monitor.add()
        self.assertEqual(len(monitor.queue), 1)
        monitor.items.setCurrentRow(0)
        monitor.remove()
        self.assertFalse(monitor.queue)

    def test_live_discovery(self):
        from time import monotonic, sleep
        from unittest.mock import patch

        from deskrelay.services.discovery import Entry

        source = self.window.monitor.sources

        def wait_for(condition):
            until = monotonic() + 4
            while not condition() and monotonic() < until:
                self.app.processEvents()
                sleep(0.01)
            self.assertTrue(condition())

        a = Entry(("a", 1), "task a", "12:00", "Çalışıyor", ("a", 1))
        b = Entry(("b", 2), "task b", "12:01", "Çalışıyor", ("b", 2))
        done = Entry(("a", 1), "task a", "12:02", "Tamamlandı", None)
        with patch("deskrelay.ui.sources.discover", return_value=[a]) as scan:
            self.window.goto(1)
            self.assertEqual(source.clock.interval(), 2000)
            source.clock.setInterval(100)
            wait_for(lambda: source.rows == [a])
            source.table.topLevelItem(0).setSelected(True)
            scan.return_value = [b, a]
            wait_for(lambda: source.rows == [b, a])
            self.assertEqual(source.selected(), [a])
            self.window.monitor.add()
            self.assertTrue(source.clock.isActive())
            self.assertTrue(self.window.monitor.items.isVisible())
            scan.return_value = [b, done]
            wait_for(lambda: source.rows == [b, done])
            self.assertFalse(source.selected())
            self.assertEqual(len(self.window.monitor.queue), 1)
            self.window.goto(0)
            self.assertFalse(source.clock.isActive())

    def test_process_label_changes_during_refresh(self):
        from deskrelay.services.discovery import Entry

        monitor = self.window.monitor
        source = monitor.sources
        key = (23, 99)
        source.display([Entry(key, "sleep", "23", "Çalışıyor", key)])
        source.table.topLevelItem(0).setSelected(True)
        monitor.add()
        terminal = Entry(key, "Terminal · sleep", "23", "Çalışıyor", key)
        source.display([terminal])
        self.assertEqual(source.selected(), [terminal])
        monitor.add()
        self.assertEqual(len(monitor.queue), 1)
        source.tabs.setCurrentIndex(1)
        source.display([terminal])
        for term in ("terminal", "sleep", "23"):
            source.search.setText(term)
            self.assertFalse(source.table.topLevelItem(0).isHidden())

    def test_process_search(self):
        from deskrelay.services.discovery import Entry

        source = self.window.monitor.sources
        source.tabs.setCurrentIndex(1)
        source.display(
            [
                Entry((15, 1), "Editor", "15", "Çalışıyor", (15, 1)),
                Entry((12, 2), "Browser", "12", "Çalışıyor", (12, 2)),
            ]
        )
        source.search.setText("12")
        self.assertTrue(source.table.topLevelItem(0).isHidden())
        self.assertFalse(source.table.topLevelItem(1).isHidden())
        source.table.topLevelItem(1).setSelected(True)
        self.window.monitor.add()
        self.assertEqual(self.window.monitor.queue[0][2], (12, 2))

    def test_source_tabs(self):
        tabs = self.window.monitor.sources.tabs
        expected = ["Tüm işler", "Çalışan işlemler"]
        expected.append("Medya")
        expected.append("Komut")
        self.assertEqual([tabs.tabText(i) for i in range(tabs.count())], expected)

    def test_all_jobs_cross_source(self):
        from deskrelay.services.discovery import Entry

        monitor = self.window.monitor
        source = monitor.sources
        self.assertEqual(source.kind, "all")
        rows = [
            Entry(("p", "t"), "Project", "12:00", "Çalışıyor", ("p", "t"), source="codex"),
            Entry((23, 1), "ffmpeg", "23", "Çalışıyor", (23, 1)),
            Entry((31, 2), "blender", "31", "Çalışıyor", (31, 2)),
        ]
        source.display(rows)
        self.assertEqual(source.table.columnCount(), 4)
        source.search.setText("işlem")
        self.assertFalse(source.table.topLevelItem(1).isHidden())
        self.assertTrue(source.table.topLevelItem(0).isHidden())
        self.assertEqual(source.table.topLevelItem(0).text(1), "Codex")
        source.search.setText("codex")
        self.assertTrue(source.table.topLevelItem(1).isHidden())
        source.search.clear()
        for index in (0, 1):
            source.table.topLevelItem(index).setSelected(True)
        monitor.add()
        self.assertEqual({k for k, _, _ in monitor.queue}, {"codex", "process"})
        source.tabs.setCurrentIndex(1)
        source.display(rows[1:])
        source.table.topLevelItem(0).setSelected(True)
        monitor.add()
        self.assertEqual(len(monitor.queue), 2)

    def test_codex_from_all_until_completion(self):
        import json
        from time import monotonic, sleep
        from unittest.mock import patch

        from deskrelay.core import jobs
        from deskrelay.services import discovery

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(jobs, "CODEX_HOME", Path(tmp)),
            patch.object(discovery, "read_media_entries", return_value=[]),
            patch.object(discovery, "read_process_entries", return_value=[(123, "demo", 1, "")]),
        ):
            log = Path(tmp) / "sessions/2026/12/19/rollout-test.jsonl"
            log.parent.mkdir(parents=True)
            log.write_text('{"payload":{"cwd":"/projects/demo"}}\n')

            def event(kind):
                with log.open("a") as target:
                    print(
                        json.dumps(
                            {"type": "event_msg", "payload": {"type": kind, "turn_id": "t"}}
                        ),
                        file=target,
                    )

            def wait_for(condition):
                until = monotonic() + 5
                while not condition() and monotonic() < until:
                    self.app.processEvents()
                    sleep(0.02)
                self.assertTrue(condition())

            event("task_started")
            self.window.goto(1)
            monitor = self.window.monitor
            source = monitor.sources
            source.search.setText("codex")
            wait_for(lambda: any(e.source == "codex" for e in source.rows))
            source.table.topLevelItem(0).setSelected(True)
            monitor.delay.setValue(0)
            monitor.arm()
            self.assertIsNotNone(monitor.timer)
            event("task_complete")
            wait_for(
                lambda: monitor.timer is None and all(e.source != "codex" for e in source.rows)
            )
            self.assertEqual(self.db.history()[0][2], "Deneme tamamlandı")
            self.desktop.power.assert_not_called()

    def test_real_script_appears_and_finishes_automatically(self):
        import subprocess
        from time import monotonic, sleep

        def wait_for(condition):
            until = monotonic() + 7
            while not condition() and monotonic() < until:
                self.app.processEvents()
                sleep(0.02)
            self.assertTrue(condition())

        self.window.goto(1)
        monitor = self.window.monitor
        source = monitor.sources
        source.tabs.setCurrentIndex(1)
        wait_for(lambda: source.future is None and source.clock.isActive())
        with subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE
        ) as child:

            def matches():
                return [i for i, row in enumerate(source.rows) if row.detail == str(child.pid)]

            source.search.setText("betik")
            wait_for(matches)
            item = source.table.topLevelItem(matches()[0])
            self.assertFalse(item.isHidden())
            self.assertTrue(item.text(0).startswith("Betik · "))
            item.setSelected(True)
            monitor.preview.setChecked(True)
            monitor.delay.setValue(0)
            monitor.arm()
            self.assertIsNotNone(monitor.timer)
            child.stdin.close()
            child.wait(timeout=5)
            wait_for(lambda: monitor.timer is None and not matches())
            self.assertEqual(self.db.history()[0][2], "Deneme tamamlandı")
            self.desktop.power.assert_not_called()

    def test_tray_follows_countdown(self):
        from deskrelay.core.jobs import CompletionTimer

        win = self.window
        self.assertFalse(win.tray_stop.isEnabled())
        win.monitor.timer = CompletionTimer([], delay=60)
        win.update_tray()
        self.assertTrue(win.tray_stop.isEnabled())
        self.assertFalse(win.tray_later.isEnabled())
        win.monitor.timer.remaining()
        win.update_tray()
        self.assertTrue(win.tray_later.isEnabled())
        win.tray_stop.trigger()
        self.assertFalse(win.tray_stop.isEnabled())
        self.assertFalse(win.tray_later.isEnabled())

    def test_history_columns(self):
        self.window.goto(2)
        self.assertTrue(self.window.history_empty.isVisible())
        self.db.record("make", "İş tamamlandı")
        self.window.goto(2)
        item = self.window.history.topLevelItem(0)
        self.assertEqual(item.text(0), "make")
        self.assertEqual(item.text(2), "İş tamamlandı")
        self.assertFalse(self.window.history_empty.isVisible())

    def test_mixed_queue_keeps_original_order(self):
        from unittest.mock import patch

        from deskrelay.services.discovery import Entry

        monitor = self.window.monitor
        source = monitor.sources
        self.window.goto(1)
        source.tabs.setCurrentIndex(3)
        monitor.cmd.setText("example")
        monitor.add()
        source.tabs.setCurrentIndex(1)
        source.display([Entry((23, 1), "make", "23", "Çalışıyor", (23, 1))])
        source.table.topLevelItem(0).setSelected(True)
        monitor.add()
        with (
            patch("deskrelay.ui.monitor.JobCommand") as command,
            patch("deskrelay.ui.monitor.ExistingProcess") as process,
        ):
            command.return_value.poll.return_value = None
            process.return_value.poll.return_value = 23
            monitor.arm()
            self.assertEqual(monitor.bar.value(), 50)
            self.assertTrue(monitor.items.item(0).text().startswith("Çalışıyor"))
            self.assertTrue(monitor.items.item(1).text().startswith("Tamamlandı"))
            self.assertFalse(source.clock.isActive())
        monitor.cancel()
        self.assertTrue(source.clock.isActive())

    def test_command_layout_stays_below_tabs(self):
        from PySide6.QtCore import QPoint

        self.window.goto(1)
        monitor = self.window.monitor
        tabs = monitor.sources.tabs
        for width, height in ((1100, 740), (920, 650)):
            self.window.resize(width, height)
            tabs.setCurrentIndex(0)
            self.app.processEvents()
            top = tabs.mapTo(monitor, QPoint()).y()
            self.assertFalse(monitor.command_panel.isVisible())
            tabs.setCurrentIndex(3)
            for queued in (False, True):
                if queued:
                    monitor.cmd.setText("example")
                    monitor.add()
                self.app.processEvents()
                self.assertEqual(tabs.mapTo(monitor, QPoint()).y(), top)
                self.assertTrue(monitor.command_panel.isVisible())
                self.assertEqual(monitor.command_panel.y(), 0)
                self.assertFalse(monitor.sources.isVisible())
                self.assertLess(monitor.cmd.geometry().bottom(), monitor.directory.y())
                self.assertTrue(monitor.command_panel.rect().contains(monitor.browse.geometry()))
            monitor.items.setCurrentRow(0)
            monitor.remove()

    def test_power_action_confirmation_precedes_command(self):
        from unittest.mock import patch

        monitor = self.window.monitor
        self.window.goto(1)
        monitor.sources.tabs.setCurrentIndex(3)
        monitor.cmd.setText("sleep 10")
        monitor.preview.setChecked(False)
        monitor.delay.setValue(0)
        self.assertEqual(monitor.action.key, "notify")
        with (
            patch.object(monitor, "review", return_value=False) as review,
            patch("deskrelay.ui.monitor.JobCommand") as command,
        ):
            for choice in monitor.action.group.buttons()[1:]:
                choice.click()
                self.assertIn(choice.text(), monitor.summary.text())
                monitor.arm()
                review.assert_called_once_with(confirm=True)
                review.reset_mock()
                self.assertIsNone(monitor.timer)
                self.assertIsNone(self.db.get("monitoring"))
                command.assert_not_called()
                self.desktop.power.assert_not_called()
        self.assertIn("sleep 10", monitor.items.item(0).text())

    def test_review_shows_all_commands_and_defaults_to_back(self):
        from PySide6.QtWidgets import QPlainTextEdit, QPushButton

        from deskrelay.ui.action_review import Review

        monitor = self.window.monitor
        monitor.sources.tabs.setCurrentIndex(3)
        for cmd in ("sleep 5", "sleep 15", "sleep 30"):
            monitor.cmd.setText(cmd)
            monitor.add()
        monitor.action.group.buttons()[-1].click()
        monitor.preview.setChecked(False)
        dialog = Review(monitor, True)
        details = dialog.findChild(QPlainTextEdit)
        self.assertTrue(details.isReadOnly())
        self.assertIn("sleep 30", details.toPlainText())
        self.assertIn(monitor.directory.text(), details.toPlainText())
        self.assertEqual(
            [b.text() for b in dialog.findChildren(QPushButton) if b.isDefault()], ["Geri dön"]
        )
        dialog.deleteLater()

    def test_confirmed_selection_is_used_when_job_finishes(self):
        from unittest.mock import patch

        monitor = self.window.monitor
        monitor.sources.tabs.setCurrentIndex(3)
        monitor.cmd.setText("example")
        monitor.action.group.buttons()[1].click()
        monitor.preview.setChecked(False)
        monitor.delay.setValue(0)

        class FakeCommand:
            def __init__(self, *args):
                self.output = Mock()

            def poll(self):
                return None

        with (
            patch.object(monitor, "review", return_value=True),
            patch("deskrelay.ui.monitor.JobCommand", FakeCommand),
        ):
            monitor.arm()
            self.assertFalse(monitor.action.isEnabled())
            monitor.action.group.buttons()[3].setChecked(True)
            monitor.jobs[0].poll = lambda: 0
            monitor.tick()
            self.desktop.power.assert_called_once_with("lock")

    def test_background_action_once_failure_and_cancel(self):
        from unittest.mock import patch

        from deskrelay.services.discovery import Entry

        w = self.window
        m = w.monitor
        m.preview.setChecked(False)
        m.action.group.buttons()[3].click()
        m.delay.setValue(0)
        with (
            patch.object(w, "alert"),
            patch.object(m, "review", return_value=True),
            patch("deskrelay.ui.monitor.ExistingProcess") as process,
        ):
            for outcome in ("cancel", "failed", "complete"):
                m.sources.display(
                    [Entry((i, 1), "worker", str(i), "Çalışıyor", (i, 1)) for i in (1, 2)]
                )
                m.sources.table.selectAll()
                jobs = [Mock(), Mock()]
                process.side_effect = jobs
                jobs[0].poll.return_value = 1
                jobs[1].poll.return_value = None
                m.arm()
                w.hide()
                self.assertTrue(m.pulse.isActive())
                if outcome == "cancel":
                    m.cancel()
                if outcome == "failed":
                    jobs[1].poll.side_effect = PermissionError("denied")
                else:
                    jobs[1].poll.return_value = 2
                m.tick()
                m.tick()
                self.assertIsNone(m.timer)
                self.assertFalse(m.pulse.isActive())
                if outcome == "complete":
                    self.desktop.power.assert_called_once_with("shutdown")
                else:
                    self.desktop.power.assert_not_called()

    def test_queue_beside_sources_with_optional_full_page(self):
        from deskrelay.services.discovery import Entry

        self.window.resize(920, 650)
        self.window.goto(1)
        monitor = self.window.monitor
        sources = monitor.sources
        sources.display(
            [Entry((i, 1), "long-job-" * 8, str(i), "Çalışıyor", (i, 1)) for i in range(12)]
        )
        sources.table.selectAll()
        monitor.add_button.click()
        self.app.processEvents()
        self.app.processEvents()
        items = monitor.items
        self.assertEqual(items.currentRow(), 11)
        visible = items.viewport().rect()
        current = items.visualItemRect(items.currentItem())
        self.assertTrue(visible.contains(current), f"{current} outside {visible}")
        self.assertEqual(current.width(), visible.width())
        self.assertGreaterEqual(items.viewport().height(), 3 * items.sizeHintForRow(0))
        self.assertTrue(sources.isVisible())
        self.assertTrue(sources.clock.isActive())
        self.assertTrue(monitor.remove_button.isVisible())
        width = items.width()
        monitor.switch_view.click()
        self.app.processEvents()
        self.assertFalse(sources.isVisible())
        self.assertTrue(items.isVisible())
        self.assertGreater(items.width(), width)
        self.assertEqual(items.count(), 12)
        monitor.switch_view.click()
        self.app.processEvents()
        self.assertTrue(monitor.start.isEnabled())
        self.assertTrue(sources.isVisible())
        self.assertTrue(sources.clock.isActive())
        for _ in range(12):
            items.setCurrentRow(0)
            monitor.remove_button.click()
        self.assertTrue(sources.isVisible())
        self.assertFalse(items.isVisible())
        self.assertFalse(monitor.switch_view.isVisible())

    def test_queue_keeps_jobs_when_adding_another_command(self):
        self.window.goto(1)
        monitor = self.window.monitor
        monitor.sources.tabs.setCurrentIndex(3)
        for i in (1, 2):
            monitor.cmd.setText(f"example {i}")
            monitor.add_button.click()
            self.app.processEvents()
            self.assertTrue(monitor.items.isVisible())
            self.assertTrue(monitor.command_panel.isVisible())
            self.assertEqual(monitor.items.count(), i)
            if i == 1:
                self.assertTrue(monitor.command_panel.isVisible())
                self.assertEqual(monitor.cmd.selectedText(), "example 1")
        monitor.remove_button.click()
        self.assertIn("example 1", monitor.items.currentItem().text())
        self.assertTrue(monitor.items.isVisible())
        self.assertTrue(monitor.start.isEnabled())

    def test_splitter_preserves_filter_and_selection(self):
        from unittest.mock import patch

        from deskrelay.services.discovery import Entry

        monitor = self.window.monitor
        sources = monitor.sources
        tasks = [Entry((i, 1), f"job {i}", str(i), "Çalışıyor", (i, 1)) for i in range(2)]
        with patch("deskrelay.ui.sources.discover", return_value=tasks):
            self.window.goto(1)
            self.window.resize(1400, 800)
            self.app.processEvents()
            sources.display(tasks)
            sources.search.setText("job")
            sources.table.topLevelItem(0).setSelected(True)
            monitor.add_button.click()
            self.app.processEvents()
            for sizes in ([380, 720], [760, 340]):
                monitor.panes.setSizes(sizes)
                self.app.processEvents()
                self.assertEqual(sources.search.text(), "job")
                self.assertEqual(sources.selected(), tasks[:1])
                self.assertTrue(monitor.items.isVisible())
                self.assertTrue(sources.table.isVisible())
                self.assertEqual(sources.table.isHeaderHidden(), sources.width() < 600)
            sources.table.topLevelItem(1).setSelected(True)
            monitor.add_button.click()
            self.assertEqual(monitor.items.count(), 2)

    def test_hide_queue_keeps_jobs_and_reveals_before_start(self):
        self.window.goto(1)
        m = self.window.monitor
        m.sources.tabs.setCurrentIndex(3)
        m.cmd.setText("example")
        m.add()
        m.toggle_queue.click()
        self.assertFalse(m.queue_panel.isVisible())
        self.assertEqual(len(m.queue), 1)
        m.cmd.setText("another")
        m.add()
        self.assertFalse(m.queue_panel.isVisible())
        self.assertIn("2", m.show_queue.text())
        m.arm()
        self.assertTrue(m.queue_panel.isVisible())
        self.assertIsNone(m.timer)
        self.assertEqual(len(m.queue), 2)

    def test_language_switch_preserves_hidden_jobs_notes_and_settings(self):
        from deskrelay.i18n import set_language
        from deskrelay.services.discovery import Entry
        from deskrelay.ui.action_review import Review

        self.addCleanup(set_language, "tr")
        w = self.window
        m = w.monitor
        w.home.fields["next"].setPlainText("İşlem")
        w.home.mode.setCurrentIndex(w.home.mode.findData("manual"))
        self.db.record("Derleme · make", "İş tamamlandı")
        m.sources.display([Entry((3, 1), "Derleme · make", "3", "Çalışıyor", (3, 1))])
        m.sources.table.topLevelItem(0).setSelected(True)
        m.add()
        m.toggle_queue.click()
        m.cmd.setText("echo Ayarlar")
        m.action.group.buttons()[3].click()
        m.preview.setChecked(False)
        w.goto(3)
        w.language.setCurrentIndex(1)
        self.assertEqual(self.db.get("language"), "en")
        self.assertEqual(w.home.fields["next"].toPlainText(), "İşlem")
        self.assertEqual(w.home.mode.currentText(), "My list")
        self.assertTrue(w.nav[3].text().endswith("Settings"))
        self.assertEqual(w.tray_stop.text(), "Cancel monitoring")
        self.assertEqual(m.show_queue.text(), "Show list (1)")
        self.assertTrue(m.queue_panel.isHidden())
        self.assertEqual(m.cmd.text(), "echo Ayarlar")
        self.assertIn("Build · make", m.items.item(0).text())
        self.assertEqual(m.sources.tabs.tabText(0), "All jobs")
        self.assertEqual(m.action.key, "shutdown")
        self.assertIn("Shut down", m.summary.text())
        review = Review(m, True)
        self.assertEqual(review.windowTitle(), "Review jobs and final action")
        review.deleteLater()
        w.goto(2)
        self.assertEqual(w.history.topLevelItem(0).text(2), "Job complete")
        self.assertEqual(self.db.history()[0][2], "İş tamamlandı")
        w.language.setCurrentIndex(0)
        self.assertEqual(w.history.topLevelItem(0).text(2), "İş tamamlandı")
        self.assertEqual(m.show_queue.text(), "Listeyi göster (1)")
        self.assertEqual(m.action.key, "shutdown")

    def test_saved_language_and_countdown_switch(self):
        from unittest.mock import patch

        from deskrelay.i18n import set_language
        from deskrelay.services.discovery import Entry

        self.addCleanup(set_language, "tr")
        self.db.save(language="en")
        w = Window(self.db, self.desktop)
        self.addCleanup(w.deleteLater)
        self.assertEqual(w.language.currentData(), "en")
        self.assertEqual(w.home.mode.currentText(), "Current session")
        m = w.monitor
        m.sources.display([Entry((3, 1), "demo", "3", "Çalışıyor", (3, 1))])
        m.sources.table.topLevelItem(0).setSelected(True)
        with patch("deskrelay.ui.monitor.ExistingProcess") as job:
            job.return_value.poll.return_value = 3
            m.arm()
            self.assertIn("left", m.progress.text())
            deadline = m.timer.deadline
            w.language.setCurrentIndex(0)
            self.assertIn("kaldı", m.progress.text())
            self.assertEqual(m.timer.deadline, deadline)
            job.return_value.poll.assert_called_once()
            m.cancel()
        self.desktop.power.assert_not_called()

    def test_queue_controls_stay_with_the_list(self):
        from PySide6.QtCore import QPoint

        from deskrelay.i18n import set_language

        self.addCleanup(set_language, "tr")
        self.window.goto(1)
        m = self.window.monitor
        m.sources.tabs.setCurrentIndex(3)
        m.cmd.setText("example")
        m.add_button.click()
        for width, height in ((920, 650), (1100, 740)):
            self.window.resize(width, height)
            for language in (0, 1):
                self.window.language.setCurrentIndex(language)
                self.app.processEvents()
                self.assertTrue(m.queue_panel.isAncestorOf(m.toggle_queue))
                self.assertLess(m.switch_view.geometry().right(), m.toggle_queue.x())
                self.assertLess(m.toggle_queue.geometry().bottom(), m.items.y())
                self.assertLess(m.items.geometry().bottom(), m.remove_button.y())
                m.switch_view.click()
                m.toggle_queue.click()
                self.app.processEvents()
                self.assertFalse(m.queue_panel.isVisible())
                self.assertTrue(m.editor.isVisible())
                self.assertTrue(m.show_queue.isVisible())
                self.assertLess(
                    m.show_queue.geometry().bottom(), m.sources.tabs.mapTo(m, QPoint()).y()
                )
                m.show_queue.click()
                self.app.processEvents()
                self.assertTrue(m.queue_panel.isVisible())
                self.assertTrue(m.editor.isVisible())
                self.assertFalse(m.show_queue.isVisible())
                self.assertEqual(m.items.count(), 1)

    def test_delay_arrows_and_language_dropdown(self):
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QStyle, QStyleOptionComboBox, QStyleOptionSpinBox

        self.window.resize(920, 650)
        delay = self.window.monitor.delay
        language = self.window.language
        for locale in ("en", "tr"):
            self.window.goto(3)
            self.app.processEvents()
            combo = QStyleOptionComboBox()
            language.initStyleOption(combo)
            arrow = language.style().subControlRect(
                QStyle.CC_ComboBox, combo, QStyle.SC_ComboBoxArrow, language
            )
            self.assertGreaterEqual(arrow.width(), 28)
            self.assertTrue(language.rect().contains(arrow))
            QTest.mouseClick(language, Qt.LeftButton, pos=arrow.center())
            self.assertTrue(language.view().isVisible())
            language.hidePopup()
            language.setCurrentIndex(language.findData(locale))
            self.window.goto(1)
            self.app.processEvents()
            delay.setValue(10)
            spin = QStyleOptionSpinBox()
            delay.initStyleOption(spin)
            up, down = [
                delay.style().subControlRect(QStyle.CC_SpinBox, spin, part, delay)
                for part in (QStyle.SC_SpinBoxUp, QStyle.SC_SpinBoxDown)
            ]
            self.assertFalse(up.intersects(down))
            self.assertEqual(up.center().x(), down.center().x())
            for rect, value in ((up, 11), (down, 10)):
                self.assertTrue(delay.rect().contains(rect))
                self.assertGreaterEqual(rect.width(), 28)
                QTest.mouseClick(delay, Qt.LeftButton, pos=rect.center())
                self.assertEqual(delay.value(), value)
            delay.setValue(0)
            QTest.mouseClick(delay, Qt.LeftButton, pos=down.center())
            self.assertEqual(delay.value(), 0)

    def test_real_processes_hidden_countdown_once(self):
        import subprocess
        from time import monotonic
        from unittest.mock import patch

        import psutil
        from PySide6.QtTest import QTest

        from deskrelay.services.discovery import Entry

        w = self.window
        w.goto(1)
        m = w.monitor
        m.delay.setValue(1)
        m.preview.setChecked(False)
        m.action.group.buttons()[3].click()
        command = [sys.executable, "-c", "input()"]
        with (
            subprocess.Popen(command, stdin=subprocess.PIPE) as first,
            subprocess.Popen(command, stdin=subprocess.PIPE) as second,
            patch.object(w, "alert"),
            patch.object(m, "review", return_value=True),
        ):
            rows = []
            for child in (first, second):
                key = child.pid, psutil.Process(child.pid).create_time()
                rows.append(Entry(key, "worker", str(child.pid), "Çalışıyor", key))
            m.sources.display(rows)
            m.sources.table.selectAll()
            m.arm()
            w.hide()
            self.assertEqual(len(m.jobs), 2)
            first.communicate(b"ok\n", timeout=10)
            m.tick()
            self.assertIsNone(m.timer.deadline)
            self.desktop.power.assert_not_called()
            second.communicate(b"ok\n", timeout=10)
            until = monotonic() + 12
            while m.timer and monotonic() < until:
                QTest.qWait(50)
            self.assertIsNone(m.timer)
            m.tick()
            self.desktop.power.assert_called_once_with("shutdown")
            self.assertEqual(len(self.db.history()), 1)
