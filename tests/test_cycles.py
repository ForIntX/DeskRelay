import json
import os
import sys
import time
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import Mock, patch

from deskrelay import diagnostics
from deskrelay.core.jobs import CompletionTimer
from deskrelay.services.browser import BrowserPlayer, BrowserWatch, Channel, decode
from deskrelay.services.cycles import Cycles, Frame, Goal, Mode
from deskrelay.services.media import MediaWatch, Playback

BASE = Frame(1, 0, "tab", "a", "playing", 0, 2, 1)


def step(job, position, event="playing", dt=1, **changes):
    p = job.previous
    frame = replace(p, seq=p.seq + 1, at=p.at + dt, event=event, position=position, **changes)
    return job.observe(frame)


def wire(f):
    data = asdict(f)
    del data["session"]
    return json.dumps(dict(data, tab=4)).encode()


class MediaCycles(unittest.TestCase):
    def test_current_video_latches_before_autoplay_and_mix(self):
        for playlist in ("", "RDmix", "PLfinite"):
            job = Cycles(replace(BASE, playlist=playlist), Goal())
            self.assertFalse(step(job, 1))
            self.assertTrue(step(job, 2, "ended"))
            self.assertTrue(step(job, 0, track="b"))
            self.assertEqual(job.completed, 1)

    def test_autoplay_count_and_wait(self):
        for target in (1, 3):
            job = Cycles(BASE, Goal(Mode.COUNT, target))
            for i in range(target):
                if i:
                    self.assertFalse(step(job, 0, "pause", dt=90))
                    self.assertFalse(step(job, 0, track=f"next{i}"))
                self.assertFalse(step(job, 1))
                self.assertEqual(step(job, 2, "ended"), i + 1 == target)
                job.observe(job.previous)
                step(job, 2, "ended")
                self.assertEqual(job.completed, i + 1)
            self.assertTrue(step(job, 0, track="another"))
            self.assertEqual(job.completed, target)

    def test_repeat_and_native_loop(self):
        for goal in (Goal(), Goal(Mode.COUNT, 3)):
            job = Cycles(replace(BASE, repeat=True), goal)
            for i in range(job.target):
                if i:
                    step(job, 0)
                step(job, 1)
                self.assertEqual(step(job, 0, "loop"), i + 1 == job.target)

    def test_playlist_from_middle_duplicates_and_repeat(self):
        job = Cycles(
            replace(BASE, playlist="PLx", index=3, total=4, repeat=True), Goal(Mode.PLAYLIST)
        )
        step(job, 1)
        self.assertFalse(step(job, 2, "ended"))
        step(job, 0, index=4)
        step(job, 1)
        self.assertTrue(step(job, 2, "ended"))
        self.assertTrue(step(job, 0, index=1))
        self.assertEqual(job.completed, 2)

    def test_playlist_change_and_missing_boundary(self):
        for changes in (dict(playlist="other"), dict(index=3), dict(total=7)):
            job = Cycles(replace(BASE, playlist="PL", index=1, total=3), Goal(Mode.PLAYLIST))
            step(job, 1)
            step(job, 2, "ended")
            with self.assertRaises(RuntimeError):
                step(job, 0, **changes)
        with self.assertRaises(RuntimeError):
            Cycles(replace(BASE, playlist="RDmix"), Goal(Mode.PLAYLIST))

    def test_ad_pause_buffering_and_recovery(self):
        for event in ("ad", "waiting", "pause", "lost", "seeking"):
            job = Cycles(BASE, Goal(Mode.COUNT, 3))
            step(job, 1)
            for _ in range(60):
                self.assertFalse(
                    step(
                        job,
                        2,
                        event,
                        dt=0.1 if event == "lost" else 15,
                        track="ad" if event == "ad" else "a",
                    )
                )
            self.assertLessEqual(len(job.history), 48)
            step(job, 1, track="a")
            step(job, 1.5, dt=0.5)
            self.assertFalse(step(job, 2, "ended", dt=0.5))
            self.assertEqual(job.completed, 1)

    def test_no_skip_seek_resume_or_wrong_tab(self):
        for event, changes in (
            ("manual", {}),
            ("playing", dict(track="other")),
            ("playing", dict(session="other")),
            ("ended", dict(dt=99)),
            ("ended", dict(dt=0.01)),
            ("loop", {}),
        ):
            job = Cycles(BASE, Goal())
            step(job, 1)
            with self.assertRaises(RuntimeError):
                step(job, 2, event, **changes)
            self.assertEqual(job.completed, 0)
        for pos in (0, 1.99):
            job = Cycles(BASE, Goal())
            step(job, 1)
            step(job, pos, "seeking")
            with self.assertRaises(RuntimeError):
                step(job, 2, "ended")

    def test_speed_short_and_rounded(self):
        for rate in (0.25, 1.0, 4.0):
            job = Cycles(replace(BASE, duration=0.2, rate=rate), Goal())
            step(job, 0.1, dt=0.1 / rate)
            self.assertTrue(step(job, 0.2, "ended", duration=0.201, dt=0.1 / rate))
        job = Cycles(BASE, Goal())
        step(job, 0.5, rate=2, dt=0.5)
        self.assertTrue(step(job, 2, "ended", dt=0.75))

    def test_live_stream_and_limits(self):
        with self.assertRaises(RuntimeError):
            Cycles(replace(BASE, duration=0), Goal())
        for n in (0, -1, 1000, True):
            with self.assertRaises(ValueError):
                Goal(Mode.COUNT, n)
        self.assertEqual(Goal(Mode.COUNT).count, 3)
        self.assertEqual(Goal(Mode.COUNT, 999).count, 999)

    def test_reject_invalid_messages(self):
        raw = json.loads(wire(BASE))
        for changes in (
            dict(action="shutdown"),
            dict(track="https://invalid"),
            dict(tab=-1),
            dict(rate=float("nan")),
            dict(position=-1),
            dict(duration=-1),
            dict(event="command"),
        ):
            with self.assertRaises(ValueError):
                decode(json.dumps(dict(raw, **changes)), "tab")

    def test_two_tabs_and_latched_job_waiting_for_process(self):
        channels = [Channel(), Channel()]
        start = time.monotonic() - 3

        def emit(channel, seq, pos, event):
            channel.receive(wire(replace(BASE, at=start + pos, position=pos, event=event, seq=seq)))

        for ch in channels:
            emit(ch, 1, 0, "playing")
        one, two = [
            BrowserWatch(BrowserPlayer(ch), ch.read()[0], goal)
            for ch, goal in zip(channels, [Goal(), Goal(Mode.COUNT, 2)])
        ]
        process = Mock()
        process.poll.side_effect = [None, True, True]
        timer = CompletionTimer([one, two, process], now=lambda: 1, delay=5)
        for ch in channels:
            emit(ch, 2, 1, "playing")
            emit(ch, 3, 2, "ended")
        channels[0].closed = True
        self.assertIsNone(timer.remaining())
        self.assertTrue(one.finished)
        self.assertFalse(two.finished)
        self.assertIsNone(timer.remaining())
        with patch("deskrelay.services.browser.time.monotonic", return_value=start + 4):
            for i in range(3):
                channels[1].receive(
                    wire(
                        replace(
                            BASE,
                            seq=4 + i,
                            at=start + 2 + i,
                            position=i,
                            event="ended" if i == 2 else "playing",
                        )
                    )
                )
            self.assertEqual(timer.remaining(), 5)
            self.assertEqual(timer.deadline, 6)

    def test_crash_or_gap_does_not_start_countdown(self):
        for gap in (False, True):
            c = Channel()
            first = replace(BASE, at=time.monotonic())
            c.receive(wire(first))
            job = BrowserWatch(BrowserPlayer(c), c.read()[0], Goal())
            if gap:
                c.receive(wire(replace(first, seq=4, event="ended", position=2)))
            else:
                c.closed = True
            timer = CompletionTimer([job], delay=0)
            with self.assertRaises(RuntimeError):
                timer.remaining()
            self.assertIsNone(timer.deadline)

    def test_linux_pause_stop_and_chromium_loss(self):
        frame = Playback("Playing", ("song",), "sample", 7, 10, 1, False)
        for status, position in (
            ("Paused", 10),
            ("Stopped", 8),
            ("Stopped", None),
            ("Stopped", 10),
        ):
            player = Mock(service="org.mpris.MediaPlayer2.chromium.test", owner=":1.2")
            player.playback.side_effect = [
                frame,
                replace(frame, position=8),
                replace(frame, position=9),
                replace(
                    frame, status=status, position=position, track=frame.track if position else ()
                ),
            ]
            now = iter([0, 0, 1, 2, 3])
            job = MediaWatch(player, frame, now=lambda: next(now))
            job.poll()
            job.poll()
            if status == "Stopped" and position == 8:
                with self.assertRaises(RuntimeError):
                    job.poll()
            else:
                self.assertEqual(job.poll(), player.owner)

    def test_log_locations(self):
        with (
            patch.object(sys, "platform", "linux"),
            patch.dict(os.environ, XDG_STATE_HOME="/tmp/state"),
        ):
            self.assertEqual(diagnostics.folder(), Path("/tmp/state/deskrelay/logs"))
        with patch.object(sys, "platform", "darwin"):
            self.assertEqual(diagnostics.folder(), Path.home() / "Library/Logs/DeskRelay")


class WorkspaceChecks(unittest.TestCase):
    def test_quoted_unicode_launch(self):
        import tempfile

        from deskrelay.platforms.windows import Windows

        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "İş takibi 東京.exe"
            app.touch()
            with patch("deskrelay.platforms.windows.subprocess.Popen") as start:
                Windows().launch('"' + str(app) + '"', [])
                start.assert_called_once()
                self.assertEqual(start.call_args.args[0], [str(app)])

    def test_minimized_disappeared_and_duplicate(self):
        from pathlib import PureWindowsPath

        from deskrelay.platforms.windows import Windows

        desktop = Windows()
        api = desktop.api = Mock()
        api.exclusion.return_value = None
        api.pid.side_effect = [123456789, ProcessLookupError(), 123456789]
        api.application.return_value = (PureWindowsPath("C:/Müzik oynatıcı/örnek.exe"), "")
        with (
            patch("deskrelay.platforms.windows.win32.enum_handles", return_value=[1, 2, 3]),
            patch("pathlib.Path.is_file", return_value=True),
        ):
            self.assertEqual([a["name"] for a in desktop.scan()], ["örnek"])

    def test_manual_folder_and_missing_folder(self):
        import tempfile

        from deskrelay.platforms.windows import Windows

        with (
            tempfile.TemporaryDirectory(prefix="Döküman Alanı ") as folder,
            patch.object(os, "startfile", create=True) as start,
        ):
            Windows().launch("folder:" + folder, [])
            start.assert_called_once_with(folder)
        with self.assertRaises(FileNotFoundError):
            Windows().launch("folder:" + folder, [])

    def test_metadata_loss_fails_closed(self):
        job = Cycles(BASE, Goal())
        step(job, 1)
        step(job, 1, "lost")
        with self.assertRaises(RuntimeError):
            step(job, 1, "lost", dt=13)
        self.assertEqual(job.completed, 0)

    def test_rounding_and_recovery(self):
        from deskrelay.services.windows_playback import SessionUnavailable

        player = Mock(service="windows", owner="edge")
        frame = Playback("Playing", ("a",), "Track", 5, 10, 1, False)
        player.playback.side_effect = [
            frame,
            SessionUnavailable(),
            replace(frame, position=7),
            replace(frame, position=8),
            replace(frame, position=9),
            replace(frame, status="Stopped", position=9.9999),
        ]
        job = MediaWatch(player, frame, now=iter([0, 0, 1, 2, 3, 4, 5]).__next__)
        for _ in range(4):
            self.assertIsNone(job.poll())
        self.assertEqual(job.poll(), "edge")
