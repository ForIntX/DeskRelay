import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from deskrelay.core.store import Store
from deskrelay.platforms import Desktop


class Sessions(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name))
        self.addCleanup(self.store.db.close)

    def test_reopen_legacy_database(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = Store(root)
            original.save(language="tr", delay=17)
            original.db.close()
            (root / "deskrelay.sqlite3").rename(root / "devam.sqlite3")
            reopened = Store(root)
            try:
                self.assertEqual(reopened.get("language"), "tr")
                self.assertEqual(reopened.get("delay"), 17)
                self.assertFalse((root / "deskrelay.sqlite3").exists())
            finally:
                reopened.db.close()

    def test_last_five_sessions(self):
        for i in range(7):
            self.store.begin(str(i))
            self.store.capture([i])
            self.store.capture([])
        self.store.begin("next")
        self.store.begin("empty")
        snapshots = [self.store.get("previous"), *self.store.get("archive")]
        self.assertEqual([s["apps"] for s in snapshots], [[6], [5], [4], [3], [2]])

    def test_launch_once(self):
        desktop = Desktop()
        desktop.scan = Mock(return_value=[])
        desktop.launch = Mock()
        app = {"id": "demo", "name": "Example"}
        self.assertEqual(desktop.restore([app, app], set()), (1, []))
        desktop.launch.assert_called_once_with("demo", [])

    def test_interrupted_session_preserves_snapshot_without_replay(self):
        self.store.begin("desktop")
        self.store.recover()
        self.store.capture(["editor"])
        self.store.save(monitoring="make", done="Saved note")
        self.assertEqual(self.store.recover(), "make")
        self.store.capture(["other"])
        self.assertEqual(self.store.get("recovered")["apps"], ["editor"])
        self.assertEqual(self.store.get("done"), "Saved note")
        self.assertIsNone(self.store.get("monitoring"))
        self.store.save(running=False)
        self.assertIsNone(self.store.recover())
        self.assertEqual(len(self.store.history()), 1)
        self.assertEqual(self.store.get("recovered")["apps"], ["editor"])

    def test_finished_monitor_does_not_reappear(self):
        self.store.save(monitoring="demo")
        self.store.record("demo", "İş tamamlandı")
        self.assertIsNone(self.store.recover())
        self.assertEqual(len(self.store.history()), 1)
