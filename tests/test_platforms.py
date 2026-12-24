import os
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deskrelay.platforms import Desktop
from deskrelay.platforms.linux import Linux, identify
from deskrelay.platforms.macos import Mac
from deskrelay.platforms.windows import Windows


class PlatformTests(unittest.TestCase):
    def test_identify(self):
        result = identify(
            "0 0 code.Code\n1 0 nemo.Nemo\n2 0 code.Code\n3 0 tk.Tk\n4 0 Devam.Devam2\n5 0 DeskRelay.DeskRelay",
            {"code": "a", "nemo": "b"},
        )
        self.assertEqual(result, (["a", "b"], ["tk"]))

    def test_restore(self):
        d = Desktop()
        with (
            patch.object(d, "scan", create=True, return_value=[{"id": "a"}]),
            patch.object(d, "launch", create=True) as launch,
        ):
            d.restore([{"id": x} for x in "abc"], ["b"])
            launch.assert_called_once_with("c", [])

    def test_platform_actions(self):
        with patch("subprocess.run") as run:
            for platform in (Mac(), Windows(), Linux()):
                platform.power("shutdown")
                self.assertTrue(run.call_args.kwargs["check"])
                self.assertIn(
                    platform.commands["shutdown"][0],
                    ("shutdown.exe", "systemctl", "/usr/bin/osascript"),
                )
            self.assertEqual(run.call_count, 3)

    def test_startup(self):
        with tempfile.TemporaryDirectory() as folder:
            for platform in (Mac(), Linux()):
                platform.start = Path(folder) / "entry"
                platform.autostart(True)
                self.assertTrue(platform.enabled())
                if isinstance(platform, Mac):
                    self.assertIn(
                        "--login", plistlib.loads(platform.start.read_bytes())["ProgramArguments"]
                    )
                else:
                    self.assertIn("--login", platform.start.read_text())
                platform.autostart(False)
                self.assertFalse(platform.enabled())

    def test_wayland(self):
        with patch.dict(os.environ, XDG_SESSION_TYPE="wayland"):
            desktop = Linux()
            self.assertTrue(desktop.unavailable)
            with self.assertRaises(RuntimeError):
                desktop.scan()

    def test_guarded_shutdown(self):
        from unittest.mock import Mock

        from deskrelay.services.actions import finish

        store, desktop = Mock(), Mock(unavailable="")
        store.get.return_value = False
        finish(store, desktop, "test", "shutdown", True)
        desktop.power.assert_not_called()
        store.capture.side_effect = OSError("disk")
        with self.assertRaises(OSError):
            finish(store, desktop, "test", "shutdown", False)
        desktop.power.assert_not_called()
        store.get.side_effect = lambda key, default=None: key == "pinned"
        finish(store, desktop, "test", "shutdown", False)
        desktop.power.assert_called_once_with("shutdown")
