import unittest
from types import SimpleNamespace

from deskrelay.i18n import language, set_language
from deskrelay.services.progress import duration, media_progress


class Progress(unittest.TestCase):
    def test_estimate(self):
        self.addCleanup(set_language, language())
        set_language("tr")
        sample = SimpleNamespace(duration=200, position=50, rate=2, status="Playing")
        self.assertEqual(media_progress(sample), "%25 · Yaklaşık 01:15 kaldı")
        sample.status = "Paused"
        self.assertEqual(media_progress(sample), "%25 · Duraklatıldı")
        sample.position = None
        self.assertEqual(media_progress(sample), "")
        self.assertEqual(duration(3605), "1:00:05")
