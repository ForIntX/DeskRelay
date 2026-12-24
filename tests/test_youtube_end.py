import json
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from deskrelay.core.jobs import CompletionTimer
from deskrelay.platforms import windows_youtube
from deskrelay.services.media import MediaWatch, Playback
from deskrelay.services.windows_playback import SessionMissing, SessionUnavailable, UnverifiedEnd
from deskrelay.services.youtube_end import PlayerEnd, for_player

PLAYING = "html5-video-player playing-mode"
ENDED = "html5-video-player countdown-running ended-mode"
KEY = ("window/document/player", "example0001")
URL = "https://www.youtube.com/watch?v=example0001"


class BrowserEndTests(unittest.TestCase):
    def setUp(self):
        self.first = Playback("Playing", ("sample",), "Demo", 9.1, 10, 1, False)
        self.player = Mock(service="windows", owner="msedge.exe")
        self.read = Mock(return_value=(KEY, PLAYING))
        self.browser = PlayerEnd(self.read, "msedge", self.first)
        self.now = 0
        self.player.playback.return_value = self.first
        self.job = MediaWatch(self.player, self.first, now=lambda: self.now)
        self.job.browser = self.browser
        self.timer = CompletionTimer([self.job], now=lambda: self.now, delay=5)
        self.stop = replace(self.first, status="Stopped", track=(), duration=None, position=0)

    def poll(self, frame, step=0.3):
        self.now += step
        self.player.playback.return_value = frame
        return self.timer.remaining()

    def advance(self):
        self.assertIsNone(self.poll(replace(self.first, position=9.4)))
        self.browser.pending.result(timeout=2)
        self.assertIsNone(self.poll(replace(self.first, position=9.7)))
        self.assertEqual(self.browser.key, KEY)
        self.read.return_value = (KEY, ENDED)

    def test_linux_metadata_reset_and_autoplay_only_start_one_countdown(self):
        self.player.service = "org.mpris.MediaPlayer2.chromium.instance42"
        self.job.timeline.edge = False
        self.advance()
        self.assertEqual(self.poll(self.stop), 5)
        deadline = self.timer.deadline
        self.assertEqual(self.poll(replace(self.first, track=("next",), position=0), 5), 0)
        self.assertEqual(self.timer.deadline, deadline)
        self.assertEqual(self.read.call_count, 2)

    def test_windows_selected_session_replaced_after_end(self):
        self.advance()
        self.player.playback.side_effect = UnverifiedEnd()
        self.assertEqual(self.poll(None), 5)

    def test_missing_session_requires_explicit_end(self):
        self.advance()
        self.job._player_alive = lambda: False
        self.read.return_value = None
        self.player.playback.side_effect = SessionMissing()
        self.assertIsNone(self.poll(None))
        self.read.return_value = (KEY, ENDED)
        with self.assertRaises(UnverifiedEnd):
            self.poll(None, 6)
        self.assertIsNone(self.timer.deadline)

    def test_session_missing_with_matching_end(self):
        self.advance()
        self.player.playback.side_effect = SessionMissing()
        self.assertEqual(self.poll(None), 5)

    def test_read_error_does_not_query_or_complete(self):
        self.advance()
        self.player.playback.side_effect = SessionUnavailable()
        self.assertIsNone(self.poll(None))
        self.assertEqual(self.read.call_count, 1)

    def test_pause_at_endpoint_without_replay_is_not_completion(self):
        self.advance()
        self.read.return_value = (KEY, "html5-video-player paused-mode")
        self.assertIsNone(self.poll(replace(self.first, status="Paused", position=10)))

    def test_paused_at_end_with_explicit_ended_mode(self):
        self.advance()
        self.assertEqual(self.poll(replace(self.first, status="Paused", position=10)), 5)

    def test_seek_invalidates_even_matching_browser_end(self):
        self.advance()
        self.assertIsNone(self.poll(replace(self.first, position=9.5)))
        with self.assertRaises(UnverifiedEnd):
            self.poll(self.stop, 0.5)

    def test_no_prior_observation(self):
        self.read.return_value = (KEY, ENDED)
        self.poll(replace(self.first, position=9.4))
        self.browser.pending.result(timeout=2)
        self.poll(replace(self.first, position=9.7))
        self.assertEqual(self.poll(self.stop), 5)

    def test_failed_provider_keeps_confirmation_and_redacts_errors(self):
        self.advance()
        self.job._player_alive = lambda: False
        self.read.side_effect = OSError("private-url")
        with self.assertLogs("deskrelay", level="ERROR") as logs, self.assertRaises(UnverifiedEnd):
            self.poll(self.stop)
        self.assertNotIn("private-url", str(logs.output))

    def test_mismatched_or_ambiguous_state(self):
        self.advance()
        for result in (
            None,
            (("new tab", KEY[1]), ENDED),
            ((KEY[0], "example0002"), ENDED),
            (KEY, ENDED + " ad-showing"),
            (KEY, ENDED + " ytp-live"),
            (KEY, ENDED + " playing-mode"),
            (KEY, ENDED + " ytp-loop"),
            (KEY, "ended-mode"),
            (KEY, "html5-video-player buffering-mode"),
        ):
            with self.subTest(result=result):
                self.read.return_value = result
                self.assertNotEqual(self.browser.snapshot(), (KEY, "ended-mode"))

    def test_title_origin_and_video_identity(self):
        self.browser.video = KEY[1]
        self.assertEqual(self.browser.match(URL + "&list=abc", "(2) Demo - YouTube"), KEY[1])
        self.assertIsNone(self.browser.match(URL, "Different - YouTube"))
        for link in (
            URL.replace("www.", "evil."),
            URL.replace("https:", "http:"),
            URL + "&v=example0002",
            URL[:-1] + "2",
        ):
            self.assertIsNone(self.browser.match(link, "Demo - YouTube"))

    def test_windows_selection_rejects_duplicate_windows_and_keeps_title_out_of_argv(self):
        with patch("deskrelay.services.youtube_end.sys.platform", "win32"):
            browser = for_player(self.player, self.first)
        self.assertEqual(browser.browser, "msedge")
        process = Mock(returncode=0)
        process.poll.return_value = None
        row = json.dumps({"key": KEY[0], "video": KEY[1], "classes": ENDED}).encode() + b"\n"
        with (
            patch.object(
                windows_youtube, "external_env", return_value={"SYSTEMROOT": "C:/Windows"}
            ),
            patch.object(windows_youtube.subprocess, "CREATE_NO_WINDOW", 0, create=True),
            patch.object(windows_youtube.subprocess, "Popen", return_value=process) as start,
        ):
            process.stdout.readline.return_value = row
            self.assertEqual(browser.snapshot(), (KEY, "ended-mode"))
            self.assertNotIn("Demo", str(start.call_args.args))
            self.assertEqual(
                start.call_args.args[0][0].replace("\\", "/"),
                "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
            )
            process.stdout.readline.return_value = b"null\n"
            self.assertIsNone(browser.snapshot())
            start.assert_called_once()
            self.assertEqual(process.stdin.write.call_count, 2)
            browser.close()
            process.terminate.assert_called_once()
            self.assertIsNone(browser.snapshot())

    def test_linux_provider_uses_selected_bus_owner(self):
        from deskrelay.services.media import MediaPlayer

        player = MediaPlayer("org.mpris.MediaPlayer2.chromium.instance42", ":1.123")
        with (
            patch("deskrelay.services.youtube_end.sys.platform", "linux"),
            patch.dict("sys.modules", {"deskrelay.platforms.linux_youtube": Mock()}),
        ):
            selection = for_player(player, self.first)
            self.assertEqual(selection.browser, ":1.123")
            self.assertIsNone(
                for_player(MediaPlayer("org.mpris.MediaPlayer2.vlc", ":1.4"), self.first)
            )

    def test_windows_rounding_with_explicit_end(self):
        self.advance()
        self.assertEqual(self.poll(replace(self.first, status="Paused", position=9.95)), 5)

    def test_transient_lag_rechecks_only_the_same_player(self):
        self.advance()
        self.read.side_effect = [(KEY, PLAYING), (KEY, ENDED)]
        with patch("deskrelay.services.youtube_end.time.sleep") as sleep:
            self.assertEqual(self.poll(self.stop), 5)
            sleep.assert_called_once()

    def frozen_timeline(self):
        # Real Edge can keep reporting the same position until the session disappears.
        self.first = replace(self.first, duration=19.021, position=12, updated=1000)
        self.player.playback.return_value = self.first
        self.job = MediaWatch(self.player, self.first, now=lambda: self.now)
        self.job.browser = self.browser
        self.timer = CompletionTimer([self.job], now=lambda: self.now, delay=5)
        self.read.slider = (5, 18)
        with patch("deskrelay.services.youtube_end.time.time", side_effect=lambda: 1000 + self.now):
            self.poll(self.first, 0.1)
            self.browser.pending.result(timeout=2)
            for _ in range(6):
                self.assertIsNone(self.poll(self.first, 1))
        self.assertEqual(self.job.timeline.steps, 0)
        self.read.return_value = (KEY, ENDED)
        self.read.slider = (18, 18)

    def test_frozen_windows_time_requires_same_player_and_slider_end(self):
        self.frozen_timeline()
        self.player.playback.side_effect = SessionMissing()
        self.assertEqual(self.poll(None, 1.5), 5)
        calls = self.read.call_count
        self.assertEqual(self.poll(None, 5), 0)
        self.assertEqual(self.read.call_count, calls)

    def test_frozen_windows_time_blocks_false_positives(self):
        for slider, identity, mode, seconds in (
            ((5, 18), KEY, ENDED, 1),
            ((19, 19), KEY, ENDED, 1),
            ((18, 18), ("next", KEY[1]), ENDED, 1),
            ((18, 18), KEY, "html5-video-player paused-mode", 1),
            ((18, 18), KEY, ENDED, 0.05),
            ((18, 18), KEY, ENDED, 8),
        ):
            with self.subTest(slider=slider, identity=identity, mode=mode, seconds=seconds):
                self.setUp()
                self.frozen_timeline()
                self.job._player_alive = lambda: False
                self.read.return_value = (identity, mode)
                self.read.slider = slider
                self.player.playback.side_effect = SessionMissing()
                self.assertIsNone(self.poll(None, seconds))
                self.assertIsNone(self.timer.deadline)

    def test_frozen_windows_seek_invalidates_earlier_samples(self):
        self.frozen_timeline()
        self.job._player_alive = lambda: False
        self.poll(replace(self.first, position=18.95, updated=1006.2), 0.1)
        self.player.playback.side_effect = SessionMissing()
        self.assertIsNone(self.poll(None, 0.9))
