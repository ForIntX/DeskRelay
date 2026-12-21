import unittest
from string import Formatter
from types import SimpleNamespace

from deskrelay.i18n import ENGLISH, language, set_language, tr
from deskrelay.services.native_media import sample
from deskrelay.services.progress import media_progress


class LanguageTests(unittest.TestCase):
    def test_catalog_placeholders(self):
        def fields(message):
            return sorted(name for _, name, _, _ in Formatter().parse(message) if name)

        for source, translation in ENGLISH.items():
            with self.subTest(source=source):
                self.assertEqual(fields(source), fields(translation))

    def test_progress_and_errors(self):
        self.addCleanup(set_language, language())
        set_language("en")
        frame = SimpleNamespace(duration=100, position=25, status="Playing", rate=1)
        self.assertEqual(media_progress(frame), "25% · About 01:15 left")
        with self.assertRaisesRegex(ValueError, "Invalid media duration"):
            sample("Playing", ("id",), "test", 0, -1, 1, False)
        set_language("unknown")
        self.assertEqual(tr("Ayarlar"), "Settings")
