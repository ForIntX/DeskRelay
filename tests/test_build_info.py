import runpy
import tempfile
import unittest
from pathlib import Path

from deskrelay.build_info import BUILD_ID


class BuildInfoTests(unittest.TestCase):
    def setUp(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "build.py"
        build = runpy.run_path(str(script))
        self.number = build["package_number"]
        self.info = build["BUILD_INFO"]

    def test_sidebar_and_package_share_one_positive_number(self):
        self.assertRegex(BUILD_ID, r"^[1-9][0-9]*$")
        self.assertEqual(self.number(self.info), BUILD_ID)

    def test_only_a_new_release_advances_the_number(self):
        with tempfile.TemporaryDirectory() as folder:
            info = Path(folder) / "build_info.py"
            info.write_text("PACKAGE_NUMBER = 1\n", encoding="utf-8")
            self.assertEqual(self.number(info), "1")
            self.assertEqual(self.number(info, advance=True), "2")
            self.assertEqual(self.number(info), "2")
            self.assertEqual(self.number(info), "2")
            self.assertEqual(self.number(info, advance=True), "3")

    def test_invalid_package_number_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            info = Path(folder) / "build_info.py"
            info.write_text("PACKAGE_NUMBER = 0\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                self.number(info)
