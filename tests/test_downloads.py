import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deskrelay.services.discovery import discover
from deskrelay.services.downloads import partial_downloads


class Downloads(unittest.TestCase):
    def test_partial_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("file.crdownload", "song.part", "done.zip"):
                (root / name).touch()
            (root / "test.download").mkdir()
            self.assertEqual(
                set(dict(partial_downloads(tmp))), {"file.crdownload", "song.part", "test.download"}
            )
            self.assertFalse(list(partial_downloads(root / "absent")))

    @patch("deskrelay.services.discovery.partial_downloads", lambda: [("a.part", "1 MiB")])
    def test_no_power_trigger(self):
        item = discover("all")[0]
        self.assertEqual(item.source, "download")
        self.assertIsNone(item.args)
