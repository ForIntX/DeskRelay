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
        (disabled,) = asyncio.run(collect(manager))
        self.assertFalse(disabled[1].can_watch)
        self.assertTrue(disabled[1].reason)
        manager.get_sessions.return_value = [self.session]
        self.assertEqual(len(asyncio.run(collect(manager))), 1)

    def test_distinct_windows_sessions_remain_bound_after_reordering(self):
        manager = Mock()
        other = Mock(source_app_user_model_id="Player")
        other.try_get_media_properties_async = AsyncMock(
            return_value=SimpleNamespace(title="Second", artist="", album_title="", track_number=0)
        )
        other.get_playback_info.return_value = self.info
        other.get_timeline_properties.return_value = self.line
        manager.get_sessions.return_value = [self.session, other]
        rows = asyncio.run(collect(manager))
        self.assertEqual(len(rows), 2)
        first, second = (p for p, f in rows)
        with patch("deskrelay.services.native_media.read_sessions", return_value=rows[::-1]):
            self.assertEqual(first.playback().title, "Video")
            self.assertEqual(second.playback().title, "Second")
        with patch("deskrelay.services.native_media.read_sessions", return_value=rows[1:]):
            with self.assertRaises(RuntimeError):
                first.playback()
        manager.get_sessions.return_value = [self.session, self.session, other]
        ambiguous = asyncio.run(collect(manager))
        self.assertEqual([f.can_watch for p, f in ambiguous], [False, True])
        with patch("deskrelay.services.native_media.read_sessions", return_value=ambiguous):
            with self.assertRaises(RuntimeError):
                first.playback()
            self.assertEqual(second.playback().title, "Second")

    def test_unknown_end(self):
        self.line.end_time = timedelta()
        with self.assertRaises(ValueError):
            snapshot(self.session, self.meta)

    def test_incomplete_or_changed_media(self):
        player = NativePlayer("windows", "Player", "Player")
        start = sample("Playing", ("A",), "A", 5, 10, 1, False)
        for final in (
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

    def test_pause_then_seek_to_end_is_not_completion(self):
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
            with self.assertRaises(RuntimeError):
                watch.poll()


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

    @patch("deskrelay.services.discovery.partial_downloads", list)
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


class WindowsPlaybackTests(TestCase):
    def watch(self, start=7, rate=1):
        self.frame = sample("Playing", ("id",), "Video", start, 10, rate, False)
        self.player = Mock(service="windows", owner="browser")
        self.player.playback.return_value = self.frame
        self.now = 0
        self.job = MediaWatch(self.player, self.frame, now=lambda: self.now)

    def step(self, pos, status="Playing", after=1, **kw):
        from dataclasses import replace

        self.now += after
        self.player.playback.return_value = replace(self.frame, position=pos, status=status, **kw)
        return self.job.poll()

    def test_stop_requires_reported_endpoint_and_progress(self):
        for rate in (0.5, 1, 2):
            self.watch(start=10 - 3 * rate, rate=rate)
            self.assertIsNone(self.step(10 - 2 * rate))
            self.assertIsNone(self.step(10 - rate, duration=10.04))
            self.assertEqual(self.step(10, "Stopped"), "browser")
            self.assertEqual(self.job.poll(), "browser")
        self.watch()
        for pos in (8, 9, 10):
            self.assertIsNone(self.step(pos))
        self.assertEqual(self.step(10, "Stopped"), "browser")

    def test_end_window_transitions_complete(self):
        for status, pos, extra in [
            ("Stopped", 9.99, {}),
            ("Paused", 10, {}),
            ("Stopped", 10, {"track": ("other",)}),
            ("Playing", 0, {"track": ("other",)}),
        ]:
            with self.subTest(status=status, pos=pos, extra=extra):
                self.watch()
                self.step(8, updated=1)
                self.step(9, updated=2)
                self.assertEqual(self.step(pos, status, **extra), "browser")

    def test_seek_loop_track_change_and_pause_abort(self):
        for status, pos, extra in [
            ("Playing", 9.5, {"repeat": True}),
            ("Stopped", 10, {"updated": 2}),
        ]:
            with self.subTest(status=status, extra=extra):
                self.watch()
                self.step(8, updated=1)
                self.step(9, updated=2)
                with self.assertRaises(RuntimeError):
                    self.step(pos, status, **extra)
        self.watch(3)
        self.step(4)
        with self.assertRaises(RuntimeError):
            self.step(5, "Stopped")
        self.watch(3)
        self.step(4)
        with self.assertRaises(RuntimeError):
            self.step(0, "Playing", track=("other",))
        self.watch(1)
        self.step(2)
        self.step(3)
        with self.assertRaises(RuntimeError):
            self.step(10, "Stopped")
        self.watch(9.7)
        with self.assertRaises(RuntimeError):
            self.step(0)

    def test_missing_or_buffering_frames_never_complete(self):
        from deskrelay.services.windows_playback import SessionUnavailable

        self.watch()
        self.step(8)
        self.step(9)
        self.player.playback.side_effect = SessionUnavailable("no session")
        self.assertIsNone(self.job.poll())
        self.player.playback.side_effect = None
        with self.assertRaises(RuntimeError):
            self.step(10, "Stopped")
        self.watch()
        self.player.playback.side_effect = SessionUnavailable("no session")
        self.assertIsNone(self.job.poll())
        self.now += 6
        with self.assertRaises(RuntimeError):
            self.job.poll()
        self.watch(start=5)
        self.assertIsNone(self.step(5, after=6))
        self.assertIsNone(self.step(5, after=2))
        self.assertIsNone(self.step(5, after=31))

    def test_windows_real_youtube_autoplay_with_countdown_gap_and_preroll_ad(self):
        from dataclasses import replace

        # Exact sequence observed in DeskRelay-Win11 deskrelay.log (2026-12-22 08:11:41..58).
        from deskrelay.services.windows_playback import SessionUnavailable

        self.frame = sample("Playing", ("yt", "v1"), "Video 1", 1328.818, 1337.321, 1, False)
        self.player = Mock(service="windows", owner="msedge.exe")
        self.player.playback.return_value = self.frame
        self.now = 0
        self.job = MediaWatch(self.player, self.frame, now=lambda: self.now)
        for _ in range(8):
            self.assertIsNone(self.step(1328.818, "Playing", after=1))
        self.assertIsNone(self.step(1337.226, "Playing", rate=0.0, after=1))
        self.assertEqual(self.step(1337.226, "Paused", rate=0.0, after=1), "msedge.exe")

        # Also verify when a transient SessionUnavailable + pre-roll ad follows pause at ~0.092s short.
        self.frame = sample("Playing", ("yt", "v2"), "Video 2", 142.267, 145.861, 1, False)
        self.player = Mock(service="windows", owner="msedge.exe")
        self.player.playback.return_value = self.frame
        self.now = 0
        self.job = MediaWatch(self.player, self.frame, now=lambda: self.now)
        for _ in range(3):
            self.assertIsNone(self.step(142.267, "Playing", after=1))
        self.assertIsNone(self.step(145.769, "Playing", rate=0.0, after=0.5))
        self.player.playback.side_effect = SessionUnavailable()
        self.now += 1
        self.assertIsNone(self.job.poll())
        self.player.playback.side_effect = None
        self.now += 1
        self.player.playback.return_value = replace(
            self.frame, status="Playing", position=0.016, duration=14.941, rate=1.0
        )
        self.assertEqual(self.job.poll(), "msedge.exe")

    def test_windows_session_missing_at_end_completes_only_if_browser_alive(self):
        from deskrelay.services.windows_playback import SessionMissing, UnverifiedEnd

        self.watch(start=7)
        self.step(8)
        self.step(9)
        self.player.playback.side_effect = SessionMissing()
        self.job._player_alive = lambda: True
        self.now += 1
        self.assertEqual(self.job.poll(), "browser")

        self.watch(start=7)
        self.step(8)
        self.step(9)
        self.player.playback.side_effect = SessionMissing()
        self.job._player_alive = lambda: False
        self.now += 1
        self.assertIsNone(self.job.poll())
        self.now += 6
        with self.assertRaises(UnverifiedEnd):
            self.job.poll()

    def test_media_watch_retries_transient_startup_unavailable(self):
        from deskrelay.services.windows_playback import SessionUnavailable

        frame = sample("Playing", ("id",), "Video", 1, 10, 1, False)
        player = Mock(service="windows", owner="msedge.exe")
        player.playback.side_effect = [SessionUnavailable("transient"), frame]
        with patch("deskrelay.services.media.time.sleep"):
            watch = MediaWatch(player, frame, now=lambda: 0)
        self.assertEqual(watch.previous, frame)
        self.assertEqual(player.playback.call_count, 2)

    def test_provider_timeline_rounding_and_rate_zero(self):
        session = Mock()
        for app in ("chrome.exe", "msedge.exe", "firefox.exe", "VLC"):
            session.source_app_user_model_id = app
            session.get_playback_info.return_value = SimpleNamespace(
                playback_rate=0, auto_repeat_mode=0, playback_status=SimpleNamespace(name="STOPPED")
            )
            session.get_timeline_properties.return_value = SimpleNamespace(
                start_time=timedelta(),
                end_time=timedelta(seconds=5),
                position=timedelta(seconds=5.02),
            )
            player, frame = snapshot(
                session, SimpleNamespace(title="Video", artist="", album_title="", track_number=1)
            )
            self.assertEqual((player.owner, frame.position, frame.rate), (app, 5, 0))

    def test_only_explicit_same_track_endpoint_survives_missing_length(self):
        for service in ("windows", "org.mpris.MediaPlayer2.chromium"):
            for position, track in [(10, ("id",)), (0, ()), (10, ("next",)), (9.99, ("id",))]:
                with self.subTest(service=service, position=position, track=track):
                    self.watch()
                    self.player.service = service
                    self.job = MediaWatch(self.player, self.frame, now=lambda: self.now)
                    self.step(8)
                    self.step(9)
                    self.assertEqual(
                        self.step(position, "Stopped", duration=None, track=track), "browser"
                    )
            # Mid-video stop with cleared duration must still be rejected.
            self.watch(start=2)
            self.player.service = service
            self.job = MediaWatch(self.player, self.frame, now=lambda: self.now)
            self.step(3)
            self.step(4)
            with self.assertRaises(RuntimeError):
                self.step(0, "Stopped", duration=None, track=())

    def test_missing_position_requires_fresh_progress(self):
        self.watch(start=5)
        self.step(6)
        self.assertIsNone(self.step(None))
        self.assertIsNone(self.step(7))
        self.assertIsNone(self.step(8))
        self.assertIsNone(self.step(9))
        self.assertEqual(self.step(10, "Stopped"), "browser")

    def test_windows_stop_retains_position_when_length_cleared(self):
        session = Mock(source_app_user_model_id="msedge.exe")
        session.get_playback_info.return_value = SimpleNamespace(
            playback_rate=1, auto_repeat_mode=0, playback_status=SimpleNamespace(name="STOPPED")
        )
        session.get_timeline_properties.return_value = SimpleNamespace(
            start_time=timedelta(), end_time=timedelta(), position=timedelta(seconds=10)
        )
        player, frame = snapshot(
            session, SimpleNamespace(title="Video", artist="", album_title="", track_number=0)
        )
        self.assertEqual(frame.track, player.track)
        self.assertEqual(frame.position, 10)
        self.assertIsNone(frame.duration)
        self.assertFalse(frame.can_watch)
