"""Local AI checkpoints, session boundaries and fail-closed action checks."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from deskrelay.core import memory
from deskrelay.core.store import Store
from deskrelay.services import restart
from deskrelay.services.actions import finish
from deskrelay.ui.action_review import Review
from deskrelay.ui.memory import Editor, MemoryDialog, summary
from deskrelay.ui.window import Window

# Resolve both modern and legacy data roots inside the test directory on every OS.
CLI = """
import sys
from unittest.mock import patch
sys.path.insert(0,sys.argv.pop(1))
root=sys.argv.pop(1)
from deskrelay import main
with patch.object(main, 'QStandardPaths') as paths, patch.object(main, 'desktop', side_effect=AssertionError):
    paths.writableLocation.return_value=root
    main.diagnostics.start=lambda: None
    sys.exit(main.main())
"""


class Checkpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="DeskRelay project ")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.db = Store(self.root)
        self.addCleanup(self.db.db.close)
        self.data = {
            "project": str(self.root),
            "name": "DeskRelay",
            "agent": "Test",
            "reference": "s1",
            "done": "Paket 4",
            "current": "AI hafızası <img src='file:///missing.png'>",
            "next": "6. MCP\n7. Profiller",
            "issues": "No credentials",
        }
        self.desktop = Mock(unavailable="")
        self.desktop.enabled.return_value = True
        self.desktop.scan.return_value = []

    def window(self):
        w = Window(self.db, self.desktop)
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.hide)
        self.addCleanup(w.monitor.cancel)
        w.alert = Mock()
        return w

    def cli(self, *args, status=0):
        src = Path(memory.__file__).resolve().parents[2]
        result = subprocess.run(
            [sys.executable, "-c", CLI, str(src), str(self.root), *args],
            cwd=self.root,
            check=False,
            capture_output=True,
            timeout=25,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return result.stdout

    def test_cli_roundtrip_across_signin_and_live_window(self):
        self.db.save(done="personal", next="protected", session="before")
        w = self.window()
        file = self.root / "input.json"
        file.write_bytes(memory.encode(self.data))
        self.cli("--save-context", str(file))
        w.goto(0)
        self.assertIn("DeskRelay", w.home.memory.text())
        self.db.recover()
        self.db.begin("new-login")
        result = json.loads(self.cli("--read-context", "."))
        for key, value in self.data.items():
            self.assertEqual(result[key], value)
        self.assertEqual(w.home.fields["done"].toPlainText(), "personal")
        self.assertEqual(self.db.get("next"), "protected")
        self.assertIsNone(self.db.get("restart_once"))
        self.assertIsNone(self.db.get("monitoring"))
        self.desktop.power.assert_not_called()
        self.cli("--verify-context", str(result["id"]), memory.fingerprint(result))

    def test_read_only_export_never_overwrites_existing_file(self):
        memory.save(self.db, self.data)
        dest = self.root / "out.json"
        self.assertEqual(memory.cli(self.db, ["--read-context", str(self.root), str(dest)]), 0)
        self.assertEqual(json.loads(dest.read_bytes())["agent"], "Test")
        with self.assertRaises(FileExistsError):
            memory.cli(self.db, ["--read-context", str(self.root), str(dest)])
        self.assertEqual(memory.cli(self.db, ["--read-context", str(self.root.parent)]), 2)

    def test_revisions_and_folders_stay_separate(self):
        first = memory.save(self.db, self.data)
        second = memory.save(self.db, dict(self.data, current="second"))
        other = self.root / "other"
        other.mkdir()
        memory.save(self.db, dict(self.data, project=str(other)))
        rows = memory.records(self.db, self.root)
        self.assertEqual([r["id"] for r in rows], [second, first])
        self.assertTrue(memory.verify(self.db, second, memory.fingerprint(rows[0])))
        self.assertFalse(memory.verify(self.db, first, memory.fingerprint(rows[1])))
        memory.delete(self.db, second)
        self.assertFalse(memory.verify(self.db, second, memory.fingerprint(rows[0])))
        self.assertEqual(memory.records(self.db, self.root)[0]["id"], first)

    def test_legacy_db_additive_migration(self):
        other = self.root / "legacy"
        other.mkdir()
        path = other / "devam.sqlite3"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE state(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        conn.execute("INSERT INTO state VALUES (?,?)", ("next", json.dumps("existing")))
        conn.commit()
        conn.close()
        db = Store(other)
        try:
            memory.save(db, self.data)
            self.assertEqual(db.get("next"), "existing")
            self.assertEqual(memory.records(db)[0]["name"], "DeskRelay")
            self.assertFalse((other / "deskrelay.sqlite3").exists())
        finally:
            db.db.close()

    def test_invalid_input_does_not_create_records_or_actions(self):
        for invalid in (
            {"next": ""},
            {"current": None},
            {"agent": "x\nx"},
            {"command": "never"},
            {"project": ""},
            {"done": "x" * 65537},
        ):
            with self.assertRaises(ValueError):
                memory.save(self.db, dict(self.data, **invalid))
        self.assertEqual(memory.records(self.db), [])
        self.assertIsNone(self.db.get("restart_once"))

    def test_editor_plain_text_language_switch_and_queue(self):
        w = self.window()
        dialog = MemoryDialog(w.home)
        self.addCleanup(dialog.deleteLater)
        editor = Editor(dialog, {})
        self.addCleanup(editor.deleteLater)
        editor.save()
        self.assertTrue(editor.error.text())
        for key, val in self.data.items():
            field = editor.inputs[key]
            if hasattr(field, "setPlainText"):
                field.setPlainText(val)
            else:
                field.setText(val)
        editor.save()
        dialog.refresh()
        self.assertIn(self.data["current"], dialog.body.toPlainText())
        self.assertIn("Next steps", summary(dialog.record))
        w.language.setCurrentIndex(w.language.findData("tr"))
        self.assertIn("Sonraki adımlar", summary(dialog.record))
        dialog.queue_check()
        self.assertEqual(w.stack.currentIndex(), 1)
        self.assertEqual(w.monitor.queue[0][0], "context")
        self.assertIsNone(w.monitor.timer)
        self.desktop.power.assert_not_called()

    def setup_job(self):
        w = self.window()
        memory.save(self.db, self.data)
        m = w.monitor
        m.add_context(memory.records(self.db)[0])
        m.select_action("shutdown")
        m.preview.setChecked(False)
        m.delay.setValue(45)
        return m

    def test_change_during_countdown_blocks_action(self):
        m = self.setup_job()
        with patch.object(m, "review", return_value=True):
            m.arm()
        self.assertIsNotNone(m.timer.deadline)
        memory.save(self.db, dict(self.data, current="updated"))
        m.timer.deadline = 0
        m.tick()
        self.assertIsNone(m.timer)
        self.desktop.power.assert_not_called()
        self.assertEqual(self.db.history()[0][2], "İşlem başarısız")

    def test_corrupt_record_fails_before_any_commands(self):
        m = self.setup_job()
        self.db.db.execute("UPDATE handoffs SET payload='{}'")
        self.db.db.commit()
        m.queue.append(("command", "never", ([sys.executable, "-V"], self.root)))
        with (
            patch.object(m, "review", return_value=True),
            patch("deskrelay.ui.monitor.JobCommand") as job,
        ):
            m.arm()
            job.assert_not_called()
        self.desktop.power.assert_not_called()

    def test_real_action_needs_prior_review_and_is_sent_once(self):
        m = self.setup_job()
        with patch.object(m, "review", return_value=False):
            m.arm()
        self.assertIsNone(m.timer)
        self.desktop.power.assert_not_called()
        with patch.object(m, "review", return_value=True):
            m.arm()
        m.timer.deadline = 0
        m.tick()
        m.tick()
        self.desktop.power.assert_called_once_with("shutdown")
        self.assertNotIn("Paket 4", str(self.db.history()))

    def test_preview_verifies_record_and_skips_power(self):
        m = self.setup_job()
        m.delay.setValue(0)
        m.preview.setChecked(True)
        m.arm()
        self.desktop.power.assert_not_called()
        self.assertEqual(self.db.history()[0][2], "Deneme tamamlandı")

    def agent_argv(self):
        # Simulate an agent resuming a specific session without a shell or network.
        script = self.root / "dummy agent.py"
        script.write_text(
            "import os,sys,json,pathlib\n"
            "assert 'DESKRELAY_RUN_KEY' not in os.environ\n"
            "assert pathlib.Path(os.environ['DESKRELAY_PROJECT']) == pathlib.Path.cwd()\n"
            "with open('received','a') as f: f.write(json.dumps([os.environ['DESKRELAY_CONTEXT_ID'], *sys.argv[1:]]))",
            encoding="utf-8",
        )
        return [sys.executable, str(script), "resume", "thread 42", "& literal"]

    def propose(self):
        memory.save(self.db, self.data, resume_argv=self.agent_argv())
        return memory.records(self.db)[0]

    def login(self, after=60):
        boot = self.db.get("restart_once")["requested"] + after
        with (
            patch.object(restart, "boot_id", return_value="new-boot"),
            patch("psutil.boot_time", return_value=boot),
        ):
            return restart.resume(self.db, True)

    def test_cli_proposal_review_and_real_child_after_shutdown(self):
        file = self.root / "notes.json"
        file.write_bytes(memory.encode(self.data))
        self.cli("--save-context", str(file), "--resume-with", *self.agent_argv())
        record = memory.records(self.db)[0]
        self.assertIsNone(self.db.get("restart_once"))
        self.assertNotIn("thread 42", summary(record))
        m = self.window().monitor
        m.add_context(record)
        m.select_action("shutdown")
        m.preview.setChecked(False)
        m.delay.setValue(0)

        def accept(dialog):
            self.assertFalse(dialog.resume_option.isChecked())
            self.assertEqual(dialog.resume["argv"], record["resume_argv"])
            dialog.resume_option.setChecked(True)
            return Review.Accepted

        with patch.object(Review, "exec", accept):
            m.arm()
        self.desktop.power.assert_called_once_with("shutdown")
        with patch.dict(os.environ, DESKRELAY_RUN_KEY="unused"):
            child = self.login(after=5 * 3600)
        self.assertEqual(child.wait(timeout=15), 0)
        self.assertIsNone(restart.resume(self.db, True))
        self.assertEqual(
            json.loads((self.root / "received").read_text()),
            [str(record["id"]), "resume", "thread 42", "& literal"],
        )
        self.assertNotIn("thread 42", str(self.db.history()))

    def test_notes_cannot_inject_commands_or_persist_grant(self):
        with self.assertRaises(ValueError):
            memory.save(self.db, dict(self.data, resume_argv=self.agent_argv()))
        with patch.dict(os.environ, DESKRELAY_RUN_KEY="dont-store"), self.assertRaises(ValueError):
            memory.save(self.db, self.data, resume_argv=[sys.executable, "dont-store"])
        for argv in ([], ["missing-app-42"], [sys.executable, "invalid\narg"]):
            with self.assertRaises(ValueError):
                memory.save(self.db, self.data, resume_argv=argv)
        self.assertFalse(memory.records(self.db))
        self.assertIsNone(self.db.get("restart_once"))

    def test_proposal_requires_opt_in_and_no_conflicting_task(self):
        m = self.window().monitor
        m.add_context(self.propose())
        m.select_action("restart")
        m.preview.setChecked(False)
        m.delay.setValue(0)
        m.wait_for_task = True
        dialog = Review(m, True)
        self.assertIsNone(dialog.resume_option)
        dialog.deleteLater()
        m.wait_for_task = False
        with patch.object(Review, "exec", return_value=Review.Accepted):
            m.arm()
        self.desktop.power.assert_called_once_with("restart")
        self.assertIsNone(self.db.get("restart_once"))

    def test_denial_test_mode_cancellation_and_changed_record(self):
        record = self.propose()
        task = restart.checkpoint_task(record)
        finish(self.db, self.desktop, "job", "shutdown", True, task)
        self.assertIsNone(self.db.get("restart_once"))
        self.desktop.power.assert_not_called()
        self.desktop.power.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            finish(self.db, self.desktop, "job", "shutdown", False, task)
        self.assertIsNone(self.db.get("restart_once"))
        self.desktop.power.reset_mock(side_effect=True)
        m = self.window().monitor
        m.add_context(record)
        m.select_action("restart")
        m.preview.setChecked(False)
        m.delay.setValue(120)

        def accept(dialog):
            dialog.resume_option.setChecked(True)
            return Review.Accepted

        with patch.object(Review, "exec", accept):
            m.arm()
            self.assertEqual(m.resume_task, task)
            m.cancel()
        self.assertIsNone(m.resume_task)
        self.desktop.power.assert_not_called()
        restart.schedule(self.db, self.desktop, task)
        memory.save(self.db, self.data)
        with patch("subprocess.Popen") as popen:
            self.assertIsNone(self.login())
            popen.assert_not_called()
        self.assertIsNone(self.db.get("restart_once"))

    def test_expired_or_substituted_command_cannot_resume(self):
        task = restart.checkpoint_task(self.propose())
        with patch("subprocess.Popen") as popen:
            restart.schedule(self.db, self.desktop, task, shutdown=True)
            self.assertIsNone(self.login(after=restart.SHUTDOWN_WINDOW + 1))
            restart.schedule(self.db, self.desktop, task)
            pending = self.db.get("restart_once")
            pending["task"]["argv"].append("extra")
            self.db.save(restart_once=pending)
            self.assertIsNone(self.login())
            popen.assert_not_called()

    def test_live_resume_needs_review_or_matching_grant(self):
        record = self.propose()
        args = ["--request-context-resume", str(record["id"])]
        self.assertFalse(restart.submit(self.db, args))
        self.db.save(monitoring="job")
        for grant in (False, True):
            gate = restart.Handoff(self.db, full_access=True)
            with (
                patch.object(Path, "cwd", return_value=self.root),
                patch.dict(os.environ, DESKRELAY_RUN_KEY=gate.run_key if grant else "wrong-key"),
            ):
                self.assertFalse(restart.submit(self.db, [args[0], "100"]))
                self.assertTrue(restart.submit(self.db, args))
                self.assertFalse(restart.submit(self.db, args))
            self.assertEqual(gate.poll(), 0 if grant else None)
            self.assertEqual(gate.task if grant else gate.proposal, restart.checkpoint_task(record))
        memory.delete(self.db, record["id"])
        with self.assertRaises(RuntimeError):
            gate.poll()
