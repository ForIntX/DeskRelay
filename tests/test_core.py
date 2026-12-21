import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from deskrelay.core.jobs import CodexTurn, CompletionTimer, JobCommand, process_state
from deskrelay.core.store import Store


class Core(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = Store(self.root)
        self.addCleanup(self.store.db.close)

    def test_sessions(self):
        s = self.store
        self.assertTrue(s.begin("a"))
        s.capture(["one"], True)
        s.capture(["two"])
        self.assertFalse(s.begin("a"))
        self.assertTrue(s.begin("b"))
        self.assertEqual(s.get("previous")["apps"], ["one"])
        self.assertFalse(s.get("pinned"))

    def test_migration_once(self):
        old = self.root / "old.json"
        text = json.dumps(
            dict(done="not", history=[["date", "name", "info"]], current=dict(ids=["a.desktop"]))
        )
        old.write_text(text)
        for _ in range(2):
            self.store.migrate(old, self.root / "missing")
        self.assertEqual(len(self.store.history()), 1)
        self.assertEqual(self.store.get("done"), "not")
        self.assertEqual(old.read_text(), text)

    def test_same_login_keeps_both_snapshots(self):
        old = self.root / "legacy.json"
        old.write_text(
            json.dumps(
                {
                    "session": "old-login",
                    "pinned": True,
                    "current": {"ids": ["code.desktop"]},
                    "previous": {"ids": ["nemo.desktop"]},
                }
            )
        )
        self.store.migrate(old, self.root / "missing", legacy_session="old-login", session="new-id")
        self.assertFalse(self.store.begin("new-id"))
        self.assertTrue(self.store.get("restore"))
        self.assertTrue(self.store.get("pinned"))
        self.assertEqual(self.store.get("current")["apps"][0]["id"], "code.desktop")
        self.assertEqual(self.store.get("previous")["apps"][0]["id"], "nemo.desktop")

    def test_explicit_restore_off(self):
        old = self.root / "legacy.json"
        old.write_text('{"restore":false}')
        self.store.migrate(old, self.root / "missing")
        self.assertFalse(self.store.get("restore"))

    def test_history(self):
        for n in range(55):
            self.store.record(str(n), "ok")
        self.assertEqual(len(self.store.history()), 50)
        self.assertEqual(self.store.history()[0][1], "54")

    def test_jobs(self):
        self.assertTrue(process_state(os.getpid()))
        for status in (0, 1):
            job = JobCommand([sys.executable, "-c", f"raise SystemExit({status})"], self.root)
            self.addCleanup(job.output.close)
            job.process.wait(timeout=5)
            if status:
                with self.assertRaises(RuntimeError):
                    job.poll()
            else:
                self.assertEqual(job.poll(), 0)

    def test_codex(self):
        path = self.root / "test.jsonl"

        def event(kind):
            with path.open("a") as f:
                print(
                    json.dumps({"type": "event_msg", "payload": {"type": kind, "turn_id": "t"}}),
                    file=f,
                )

        event("task_started")
        job = CodexTurn(path, "t")
        self.assertIsNone(job.poll())
        event("turn_aborted")
        with self.assertRaises(RuntimeError):
            job.poll()

    def test_timer(self):
        job = Mock()
        job.poll.side_effect = [None, 1, 1, None]
        timer = CompletionTimer([job], now=lambda: 0, delay=10)
        self.assertIsNone(timer.remaining())
        self.assertEqual(timer.remaining(), 10)
        timer.postpone()
        self.assertEqual(timer.remaining(), 310)
        self.assertIsNone(timer.remaining())
