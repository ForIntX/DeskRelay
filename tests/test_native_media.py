import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch

from deskrelay.platforms.windows_media import collect, snapshot
from deskrelay.services.media import MediaWatch
from deskrelay.services.native_media import NativePlayer, sample


class NativeTests(TestCase):
    def setUp(self):
        self.meta = SimpleNamespace(title="Video", artist="", album_title="", track_number=0)
        self.session = Mock(source_app_user_model_id="Player")
        self.session.try_get_media_properties_async = AsyncMock(return_value=self.meta)
        self.info = SimpleNamespace(
            playback_status=SimpleNamespace(name="PLAYING"), playback_rate=1, auto_repeat_mode=0
        )
        self.line = SimpleNamespace(
            start_time=timedelta(seconds=4),
            position=timedelta(seconds=6),
            end_time=timedelta(seconds=14),
        )
        self.session.get_playback_info.return_value = self.info
        self.session.get_timeline_properties.return_value = self.line

    def test_windows_times_and_repeat(self):
        player, s = snapshot(self.session, self.meta)
        self.assertEqual((s.position, s.duration), (2, 10))
        self.assertTrue(s.can_watch)
        self.info.auto_repeat_mode = 1
        self.assertFalse(snapshot(self.session, self.meta)[1].can_watch)

    def test_ambiguous_windows_sessions(self):
        manager = Mock()
        manager.get_sessions.return_value = [self.session, self.session]
        self.assertEqual(asyncio.run(collect(manager)), [])
        manager.get_sessions.return_value = [self.session]
        self.assertEqual(len(asyncio.run(collect(manager))), 1)

    def test_unknown_end(self):
        self.line.end_time = timedelta()
        with self.assertRaises(ValueError):
            snapshot(self.session, self.meta)

    def test_incomplete_or_changed_media(self):
        player = NativePlayer("windows", "Player", "Player")
        start = sample("Playing", ("A",), "A", 5, 10, 1, False)
        for final in (
            [],
            [(player, sample("Stopped", ("A",), "A", 5, 10, 1, False))],
            [(player, sample("Paused", ("B",), "B", 10, 10, 1, False))],
        ):
            with patch(
                "deskrelay.services.native_media.read_sessions",
                side_effect=[[(player, start)], final],
            ):
                watch = MediaWatch(player, start)
                with self.assertRaises(RuntimeError):
                    watch.poll()

    def test_pause_then_finish(self):
        player = NativePlayer("windows", "Player", "Player")
        frames = [
            sample(state, ("A",), "A", pos, 10, 1, False)
            for state, pos in (("Playing", 1), ("Paused", 3), ("Stopped", 10))
        ]
        with patch(
            "deskrelay.services.native_media.read_sessions",
            side_effect=[[(player, s)] for s in frames],
        ):
            watch = MediaWatch(player, frames[0])
            self.assertIsNone(watch.poll())
            self.assertEqual(watch.poll(), "Player")


class QuickTimeTests(TestCase):
    def setUp(self):
        self.movie = {
            "title": "Film",
            "file": "/Movies/film.mov",
            "playing": True,
            "position": 20,
            "duration": 100,
            "repeat": False,
        }

    def test_documents(self):
        from deskrelay.platforms.macos_media import parse

        self.assertEqual(parse([self.movie, self.movie]), [])
        self.assertEqual(parse([{**self.movie, "position": None}]), [])
        self.assertEqual(parse([{**self.movie, "duration": float("nan")}]), [])
        self.assertFalse(parse([{**self.movie, "repeat": True}])[0][1].can_watch)

    @patch("deskrelay.platforms.macos_media.subprocess.run")
    def test_access_denied(self, run):
        from deskrelay.platforms.macos_media import sessions

        run.return_value.returncode = 1
        with self.assertRaisesRegex(RuntimeError, "Automation|Otomasyon"):
            sessions()

    def test_background_completion(self):
        from time import monotonic, sleep
        from deskrelay.platforms.macos_media import parse
        from deskrelay.services.native_media import BackgroundWatch

        player, start = parse([self.movie])[0]
        final = parse([{**self.movie, "position": 100, "playing": False}])
        with patch(
            "deskrelay.services.native_media.read_sessions", side_effect=[[(player, start)], final]
        ):
            watch = BackgroundWatch(player, start)
            limit = monotonic() + 3
            while watch.poll() is None and monotonic() < limit:
                sleep(0.01)
            self.assertEqual(watch.poll(), player.owner)


class IntegrationTests(TestCase):
    @patch("deskrelay.services.discovery.native_entries")
    def test_quicktime_opt_in(self, read):
        from deskrelay.services.discovery import discover

        with patch("deskrelay.services.discovery.sys.platform", "darwin"):
            self.assertEqual(discover("media"), [])
            read.assert_not_called()
            read.return_value = []
            discover("media", quicktime=True)
            read.assert_called_once_with("quicktime")

    @patch("deskrelay.services.discovery.partial_downloads", lambda: [])
    @patch("deskrelay.services.discovery.read_process_entries", return_value=[])
    @patch("deskrelay.services.discovery.read_codex_entries", return_value=[])
    @patch("deskrelay.services.discovery.native_entries")
    def test_windows_all_jobs(self, read, codex, processes):
        from deskrelay.services.discovery import discover

        player = NativePlayer("windows", "player.exe", "Player")
        frame = sample("Playing", ("A",), "Video", 5, 10, 1, False)
        read.return_value = [(player, frame)]
        with patch("deskrelay.services.discovery.sys.platform", "win32"):
            (job,) = discover("all")
        self.assertEqual((job.name, job.detail, job.source), ("Video", "Player", "media"))
        self.assertEqual(job.args, (player, frame))
