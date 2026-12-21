import unittest
from pathlib import Path
from unittest.mock import patch

from deskrelay.services.discovery import discover


class Discovery(unittest.TestCase):
    @patch("deskrelay.services.discovery.read_codex_entries")
    def test_active_first_with_history(self, read):
        read.return_value = [
            (Path("x"), "~/project", "12:04", ("task_complete", "a")),
            (Path("y"), "~/project", "12:03", ("task_started", "b")),
            (Path("z"), "~/other", "12:02", ("turn_aborted", "c")),
        ]
        rows = discover("codex")
        self.assertEqual([r.status for r in rows], ["Çalışıyor", "Tamamlandı", "Durduruldu"])
        self.assertEqual(rows[0].args, ("y", "b"))
        self.assertTrue(all(r.args is None for r in rows[1:]))

    @patch("deskrelay.services.discovery.read_process_entries")
    def test_pid_reuse(self, read):
        read.return_value = [(23, "test", 1, ""), (23, "test", 2, "")]
        a, b = discover("process")
        self.assertNotEqual(a.key, b.key)

    @patch("deskrelay.services.discovery.sys.platform", "linux")
    @patch("deskrelay.services.discovery.read_media_entries", side_effect=OSError("no bus"))
    @patch(
        "deskrelay.services.discovery.read_process_entries",
        return_value=[(23, "ffmpeg", 1, "Medya işleme")],
    )
    @patch("deskrelay.services.discovery.read_codex_entries")
    @patch("deskrelay.services.discovery.partial_downloads", lambda: [])
    @patch("deskrelay.services.discovery.browser_hints", lambda services: [])
    def test_all_sources_independent(self, codex, processes, media):
        codex.return_value = [
            (Path("x"), "~/project", "12:04", ("task_complete", "a")),
            (Path("y"), "~/project", "12:03", ("task_started", "b")),
        ]
        entries = discover("all")
        self.assertEqual([r.source for r in entries], ["codex", "process", "media"])
        self.assertEqual(entries[1].args, (23, 1))
        self.assertIsNone(entries[-1].args)

    def test_log_cache_reads_only_changes(self):
        import tempfile
        from deskrelay.core import jobs

        with tempfile.TemporaryDirectory() as tmp, patch.object(jobs, "CODEX_HOME", Path(tmp)):
            log = Path(tmp) / "sessions/2026/12/19/rollout-job.jsonl"
            log.parent.mkdir(parents=True)
            log.write_text(
                '{}\n{"type":"event_msg","payload":{"type":"task_started","turn_id":"1"}}\n'
            )
            with patch.object(jobs, "codex_snapshot", wraps=jobs.codex_snapshot) as scan:
                self.assertEqual(discover("codex")[0].status, "Çalışıyor")
                discover("codex")
                self.assertEqual(scan.call_count, 1)
                with log.open("a") as stream:
                    stream.write(
                        '{"type":"event_msg","payload":{"type":"task_complete","turn_id":"1"}}\n'
                    )
                self.assertEqual(discover("codex")[0].status, "Tamamlandı")
                self.assertEqual(scan.call_count, 2)
