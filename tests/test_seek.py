import unittest
from dataclasses import replace
from unittest.mock import Mock

from deskrelay.core.jobs import CompletionTimer
from deskrelay.i18n import tr
from deskrelay.services.cycles import Cycles, Frame, Goal
from deskrelay.services.media import MediaWatch, Playback
from deskrelay.services.progress import media_progress
from deskrelay.services.windows_playback import SessionUnavailable


class SeekTests(unittest.TestCase):
    def setUp(self):
        self.sample = Playback("Playing", ("edge", "video"), "demo", 9.8, 10, 1, False, updated=0)
        self.player = Mock(service="windows", owner="msedge.exe")
        self.player.playback.return_value = self.sample
        self.now = 0
        self.job = MediaWatch(self.player, self.sample, now=lambda: self.now)
        self.timer = CompletionTimer([self.job], now=lambda: self.now, delay=3)

    def read(self, position, status="Playing", after=0.25):
        self.now += after
        self.player.playback.return_value = replace(
            self.sample, position=position, status=status, updated=self.now
        )
        return self.timer.remaining()

    def test_arrow_keys_recover_then_countdown_once(self):
        for pos in (2, 7, 2, 7, 0, 5, 9.25, 9.5, 9.75):
            self.assertIsNone(self.read(pos))
        self.assertEqual(self.read(10, "Stopped"), 3)
        deadline = self.timer.deadline
        self.assertEqual(self.read(0, after=3), 0)
        self.assertEqual(self.timer.deadline, deadline)

    def test_seek_to_endpoint_is_not_completion(self):
        self.read(4)
        self.read(4.25)
        self.read(4.5)
        with self.assertRaises(RuntimeError):
            self.read(10, "Stopped")
        self.assertIsNone(self.timer.deadline)

    def test_edge_paused_at_end_can_seek_back(self):
        # Pausing before the endpoint tolerance must not trigger completion.
        self.sample = replace(self.sample, position=8.5)
        self.player.playback.return_value = self.sample
        self.job = MediaWatch(self.player, self.sample, now=lambda: self.now)
        self.timer = CompletionTimer([self.job], now=lambda: self.now, delay=3)
        self.assertIsNone(self.read(9.0, "Paused"))
        self.assertIsNone(self.read(9.0, "Paused", after=120))
        self.assertIsNone(self.read(5))
        self.assertIsNone(self.timer.deadline)

    def test_edge_lost_not_success(self):
        self.player.playback.side_effect = SessionUnavailable()
        self.assertIsNone(self.timer.remaining())
        self.now = 7
        with self.assertRaisesRegex(RuntimeError, "YouTube"):
            self.timer.remaining()
        self.assertIsNone(self.timer.deadline)

    def test_percent_is_not_completion(self):
        self.assertIn("00:01", media_progress(replace(self.sample, position=9.99)))
        self.assertEqual(
            media_progress(replace(self.sample, position=10)), tr("Bitiş doğrulaması bekleniyor.")
        )
        self.assertNotIn("99", media_progress(replace(self.sample, position=10, status="Paused")))

    def test_browser_after_multiple_seeks(self):
        first = Frame(1, 0, "tab", "a", "playing", 0, 100, 1)
        job = Cycles(first, Goal())
        for seq, (event, pos) in enumerate(
            [
                ("seeking", 90),
                ("playing", 90),
                ("seeking", 85),
                ("seeking", 99.25),
                ("playing", 99.25),
                ("playing", 99.5),
                ("playing", 99.75),
            ],
            2,
        ):
            self.assertFalse(
                job.observe(replace(first, event=event, position=pos, seq=seq, at=seq * 0.25))
            )
        self.assertTrue(job.observe(replace(first, event="ended", position=100, seq=9, at=2.25)))
        self.assertEqual(job.completed, 1)

    def test_windows_brief_stop_between_gui_ticks_latches_before_autoplay(self):
        from deskrelay.services.native_media import BackgroundWatch

        start = replace(self.sample, position=9.82)
        self.player.playback.reset_mock()
        self.player.playback.side_effect = [
            start,
            replace(start, position=9.88, updated=1),
            replace(start, position=9.94, updated=2),
            replace(start, position=10, status="Stopped", updated=3),
            replace(start, track=("edge", "next"), position=0, updated=4),
        ]
        task = BackgroundWatch(self.player, start)
        self.addCleanup(task.cancel)
        watch = task.pending.result(timeout=3)
        # The first two real monotonic reads may share a tick on Windows.
        # Drive the synthetic positions with matching 60 ms sample times.
        start_at = watch.timeline.moved_at
        watch.now = iter(start_at + i * 0.06 for i in range(1, 5)).__next__
        self.assertIsNone(task.poll())
        task.pending.result(timeout=3)
        self.assertEqual(task.poll(), self.player.owner)
        self.assertEqual(task.poll(), self.player.owner)
        self.assertEqual(self.player.playback.call_count, 4)

    def test_autoplay_without_stop_dispatches_once(self):
        self.read(9.9)
        self.read(10)
        self.player.playback.return_value = replace(self.sample, track=("edge", "next"), position=0)
        self.assertEqual(self.timer.remaining(), 3)
        deadline = self.timer.deadline
        self.assertIsNotNone(deadline)
        self.now += 3
        self.assertEqual(self.timer.remaining(), 0)
        self.assertEqual(self.timer.deadline, deadline)

    def test_early_track_change_before_end_window_aborts(self):
        self.sample = replace(self.sample, position=4.0)
        self.player.playback.return_value = self.sample
        self.job = MediaWatch(self.player, self.sample, now=lambda: self.now)
        self.timer = CompletionTimer([self.job], now=lambda: self.now, delay=3)
        self.assertIsNone(self.read(4.5))
        self.player.playback.return_value = replace(self.sample, track=("edge", "next"), position=0)
        with self.assertRaisesRegex(RuntimeError, "YouTube"):
            self.timer.remaining()
        self.assertIsNone(self.timer.deadline)

    def test_seek_near_end_then_play_into_autoplay_completes(self):
        self.sample = replace(self.sample, position=2.0)
        self.player.playback.return_value = self.sample
        self.job = MediaWatch(self.player, self.sample, now=lambda: self.now)
        self.timer = CompletionTimer([self.job], now=lambda: self.now, delay=3)
        self.assertIsNone(self.read(8.8))
        self.assertIsNone(self.read(9.1))
        self.assertIsNone(self.read(9.5))
        self.assertIsNone(self.read(9.9))
        self.player.playback.return_value = replace(self.sample, track=("edge", "next"), position=0)
        self.assertEqual(self.timer.remaining(), 3)
        self.now += 3
        self.assertEqual(self.timer.remaining(), 0)

    def test_ended_and_next_video_in_one_poll_count_down_once(self):
        import time

        from deskrelay.services.browser import BrowserPlayer, BrowserWatch, Channel

        channel = Channel()
        first = Frame(1, time.monotonic() - 2, channel.id, "a", "playing", 8, 10, 1)
        channel.frames.append(first)
        watch = BrowserWatch(BrowserPlayer(channel), first, Goal())
        timer = CompletionTimer([watch], delay=1, now=lambda: self.now)
        for seq, (track, event, pos, at) in enumerate(
            [("a", "playing", 9, 1), ("a", "ended", 10, 2), ("b", "playing", 0, 2)], 2
        ):
            channel.frames.append(
                replace(first, seq=seq, track=track, event=event, position=pos, at=first.at + at)
            )
        self.assertEqual(timer.remaining(), 1)
        self.now = 2
        self.assertEqual(timer.remaining(), 0)
        self.assertEqual(watch.machine.completed, 1)
