import unittest
from unittest.mock import Mock, patch

import psutil

from deskrelay.core.jobs import read_process_entries
from deskrelay.core.process_labels import process_label
from deskrelay.services.discovery import discover


class ProcessLabels(unittest.TestCase):
    def test_tools(self):
        for name, expected in [
            ("wget", "İndirme"),
            ("aria2c.exe", "İndirme"),
            ("MSBuild.EXE", "Derleme"),
            ("rsync", "Dosya aktarımı"),
            ("Robocopy.exe", "Dosya aktarımı"),
            ("curl", "Dosya aktarımı"),
            ("ffmpeg", "Medya işleme"),
            ("7z", "Arşiv"),
        ]:
            with self.subTest(name=name):
                p = Mock()
                self.assertEqual(process_label(p, name, 0), expected)
                p.cmdline.assert_not_called()

    def test_commands(self):
        for name, args, expected in [
            ("node.exe", [r"C:\npm\npm-cli.js", "run", "build"], "Derleme"),
            ("python3.12", ["-m", "yt_dlp", "secret"], "İndirme"),
            ("python", ["-m", "pip", "install"], "Paket kurulumu"),
            ("cmake", ["--build", "."], "Derleme"),
            ("cargo", ["build"], "Derleme"),
            ("bash", ["job.sh"], "Betik"),
            ("powershell.exe", ["-File", "test.ps1"], "Betik"),
            ("dotnet", ["run", "build"], ""),
            ("npm", ["run", "dev"], ""),
            ("bash", [], ""),
        ]:
            p = Mock()
            p.cmdline.return_value = [name, *args]
            with self.subTest(name=name):
                self.assertEqual(process_label(p, name, 3), expected)

    def test_terminal_and_unavailable(self):
        p = Mock()
        p.terminal.return_value = "/dev/pts/1"
        self.assertEqual(process_label(p, "sleep", 59), "")
        self.assertEqual(process_label(p, "sleep", 60), "Terminal")
        self.assertEqual(process_label(p, "vim", 60), "")
        p.cmdline.side_effect = psutil.AccessDenied(5)
        self.assertEqual(process_label(p, "python", 60), "")
        p.terminal.side_effect = psutil.NoSuchProcess(5)
        self.assertEqual(process_label(p, "sleep", 60), "")

    @patch("deskrelay.core.jobs.psutil.process_iter")
    @patch("deskrelay.core.jobs.psutil.Process")
    def test_ranking_privacy_and_identity(self, current, processes):
        current.return_value.username.return_value = "me"

        def task(pid, name, user):
            p = Mock(pid=pid, info={"username": user, "name": name, "create_time": pid})
            p.terminal.return_value = None
            p.cmdline.return_value = [name, "-c", "secret"]
            return p

        other = task(88, "python", "another")
        processes.return_value = [other, task(42, "editor", "me"), task(30, "python", "me")]
        self.assertEqual(read_process_entries()[0], (30, "python", 30, "Betik"))
        rows = discover("process")
        self.assertEqual([e.name for e in rows], ["Betik · python", "editor"])
        self.assertEqual(rows[0].args, (30, 30))
        self.assertNotIn("secret", repr(rows))
        other.cmdline.assert_not_called()
