import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "install_user", Path(__file__).resolve().parents[1] / "packaging/install_user.py"
)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class Install(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / "demo space"
        self.data = self.project / "data"
        self.config = self.project / "config"
        app = self.project / "dist/DeskRelay"
        (app / "_internal").mkdir(parents=True)
        (app / "DeskRelay").touch(mode=0o755)
        (self.project / "packaging").mkdir()
        (self.project / "packaging/deskrelay.png").touch()
        self.old = self.config / "autostart/kaldigim-yer.desktop"
        self.old.parent.mkdir(parents=True)
        self.old.write_text("old")
        self.login = self.old.with_name("deskrelay.desktop")

    def test_upgrade(self):
        backup = installer.install(self.project, self.data, self.config, True)
        self.assertEqual((backup / "autostart" / self.old.name).read_text(), "old")
        self.assertFalse(self.old.exists())
        self.assertIn("--login", self.login.read_text())
        shortcuts = self.project / "shortcuts"
        shortcut = shortcuts / "DeskRelay.desktop"
        self.assertEqual(list(shortcuts.iterdir()), [shortcut])
        self.assertNotIn("--monitor", shortcut.read_text())
        self.login.unlink()
        installer.install(self.project, self.data, self.config)
        self.assertFalse(self.login.exists())

    def test_replace_two_shortcuts_and_preserve_autostart(self):
        folder = self.project / "shortcuts"
        folder.mkdir()
        previous = self.login.with_name("devam2.desktop")
        self.old.unlink()
        previous.write_text("old login")
        for name in ("My Workspace.desktop", "After Jobs Finish.desktop"):
            (folder / name).write_text("old shortcut")
        backup = installer.install(self.project, self.data, self.config, True)
        self.assertEqual(list(folder.iterdir()), [folder / "DeskRelay.desktop"])
        self.assertEqual(len(list((backup / "shortcuts").iterdir())), 2)
        self.assertFalse(previous.exists())
        self.assertIn("--login", self.login.read_text())

    def test_rollback(self):
        with (
            patch.object(installer.shutil, "which", return_value="validator"),
            patch.object(installer.subprocess, "run", side_effect=OSError("failed")),
        ):
            with self.assertRaises(OSError):
                installer.install(self.project, self.data, self.config)
        self.assertTrue(self.old.exists())
        self.assertFalse(self.login.exists())
