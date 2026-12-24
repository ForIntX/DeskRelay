"""Optional, read-only corroboration for a selected browser media session."""

import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from ..diagnostics import failure, log
from .youtube import video_id

_lookups = ThreadPoolExecutor(max_workers=2, thread_name_prefix="browser-lookup")


def for_player(player, frame):
    if not frame.title.strip():
        return None
    if sys.platform == "linux" and player.service.startswith(
        ("org.mpris.MediaPlayer2.chromium.", "org.mpris.MediaPlayer2.chrome.")
    ):
        from ..platforms.linux_youtube import read

        return PlayerEnd(read, player.owner, frame)
    if sys.platform == "win32" and player.service == "windows":
        owner = player.owner.casefold()
        if owner.startswith(("msedge", "microsoft.microsoftedge", "microsoftedge")):
            browser = "msedge"
        elif owner.startswith(("chrome", "googlechrome")):
            browser = "chrome"
        else:
            return None
        from ..platforms.windows_youtube import Reader

        return PlayerEnd(Reader(), browser, frame)
    return None


class PlayerEnd:
    def __init__(self, read, browser, frame):
        self.read = read
        self.browser = browser
        self.title = frame.title.strip()
        self.video = frame.youtube_id
        self.key = None
        self.attempts = 0
        self.retry_at = 0
        self.pending = None
        self.unregistered = False
        self.reset_progress()

    def close(self):
        if self.pending:
            self.pending.cancel()
        if hasattr(self.read, "close"):
            self.read.close()

    def match(self, url, title):
        if not url.startswith("https://www.youtube.com/watch?"):
            return None
        title = re.sub(r"^\(\d+\) ", "", title)
        if title != self.title + " - YouTube":
            return None
        try:
            video = video_id(url)
        except ValueError:
            return None
        return video if not self.video or self.video == video else None

    def snapshot(self):
        try:
            result = self.read(self.browser, self)
            if not result:
                return None
            key, classes = result
            tokens = set(classes.split())
            if (
                not key
                or "html5-video-player" not in tokens
                or tokens.intersection(
                    {"ad-showing", "ad-interrupting", "ytp-live", "ytp-live-stream", "ytp-loop"}
                )
            ):
                return None
            modes = tokens.intersection(
                {"playing-mode", "ended-mode", "paused-mode", "unstarted-mode", "buffering-mode"}
            )
            if len(modes) == 1:
                return key, modes.pop()
        except (
            OSError,
            RuntimeError,
            subprocess.SubprocessError,
            LookupError,
            TypeError,
            ValueError,
            AttributeError,
        ) as error:
            # Optional OS accessibility providers can disappear between calls.
            # Never expose their responses or use a read failure as evidence.
            failure("browser player observation", error)
        return None

    def reset_progress(self):
        self.anchor = self.expected = self.slider_max = None
        self.first_playing = self.last_playing = None
        self.check_at = 0

    def _playing(self, frame, now):
        # Chromium on Windows can leave GSMTC at the initial position for
        # the entire video. The hidden slider can also freeze until the end.
        slider = getattr(self.read, "slider", None)
        if not isinstance(slider, tuple) or frame.updated is None:
            return
        position, maximum = slider
        if not (
            isinstance(position, (int, float))
            and isinstance(maximum, (int, float))
            and 0 <= position < maximum
            and abs(frame.duration - maximum) <= 1.5
        ):
            self.reset_progress()
            return
        if self.first_playing is None:
            self.first_playing = now
        self.last_playing = now
        self.slider_max = maximum
        self.check_at = now + (0.65 if self.expected and self.expected - now < 12 else 8)

    def bind(self, frame, now):
        if frame.updated is not None:
            anchor = (frame.updated, frame.position, frame.rate)
            if frame.status != "Playing" or frame.rate <= 0:
                self.reset_progress()
                return
            if anchor != self.anchor:
                self.reset_progress()
                self.anchor = anchor
                age = time.time() - frame.updated
                if -0.5 <= age <= frame.duration / frame.rate:
                    self.expected = now + (frame.duration - frame.position) / frame.rate - age

        # A cold UI Automation lookup must not delay the system media polls.
        if self.pending:
            if not self.pending.done():
                return
            result = self.pending.result()
            self.pending = None
            if result and result[1] == "playing-mode":
                self.key = result[0]
                self._playing(frame, now)
                log.info("browser player bound during playback")
            elif self.attempts >= 3:
                log.info("browser player unavailable after lookup attempts")
                self.close()
        if (
            self.key
            or self.attempts >= 3
            or now < self.retry_at
            or frame.status != "Playing"
            or frame.rate <= 0
        ):
            return
        self.attempts += 1
        self.retry_at = now + 2
        self.pending = _lookups.submit(self.snapshot)

    def refresh(self, frame, now):
        if not self.key or self.expected is None or now < self.check_at:
            return False
        self.check_at = now + 1
        result = self.snapshot()
        if result == (self.key, "playing-mode"):
            self._playing(frame, now)
            return True
        if result != (self.key, "ended-mode"):
            self.reset_progress()
        return False

    def _slider_ready(self, now):
        return (
            self.expected is not None
            and -0.35 <= now - self.expected <= 2.0
            and self.first_playing is not None
            and now - self.first_playing >= 1.0
            and self.last_playing is not None
            and self.last_playing > self.first_playing
            and 0 <= now - self.last_playing <= 2.5
        )

    def mode_for_bound(self):
        if not self.key:
            return None
        result = self.snapshot()
        if result and result[0] == self.key:
            return result[1]
        return None

    def blocks_inferred_end(self):
        if not self.key:
            return False
        result = self.snapshot()
        if not result or result[0] != self.key:
            return False
        if result[1] == "paused-mode":
            return True
        slider = getattr(self.read, "slider", None)
        if (
            isinstance(slider, tuple)
            and len(slider) == 2
            and isinstance(slider[0], (int, float))
            and isinstance(slider[1], (int, float))
            and slider[1] > 0
            and slider[1] - slider[0] > 2.5
        ):
            return True
        return False

    def ended(self, timeline, frame, now):
        if (
            not self.key
            or timeline.lost_at is not None
            or frame.status != "Playing"
            or frame.repeat
            or frame.rate <= 0
        ):
            return False
        elapsed = now - timeline.moved_at
        left = (frame.duration - frame.position) / frame.rate
        advancing = (
            not timeline.seeking
            and timeline.steps >= 2
            and 0 <= elapsed <= 1.5
            and 0 <= left <= min(1.5, elapsed + 0.25)
        )
        if not advancing and not self._slider_ready(now):
            log.info(
                "browser end blocked: progress not verified steps=%s seek=%s",
                timeline.steps,
                timeline.seeking,
            )
            return False
        # OS metadata may be cleared just before the accessibility tree updates.
        # A replacement document, a missing player or another mode fails closed.
        result = self.snapshot()
        if result == (self.key, "playing-mode"):
            time.sleep(0.15)
            result = self.snapshot()
        if result == (self.key, "ended-mode"):
            if not advancing and self.read.slider != (self.slider_max, self.slider_max):
                log.info("browser end blocked: slider endpoint missing")
                return False
            if not advancing:
                log.info("browser slider endpoint verified with stale system timeline")
            log.info("media end verified by bound browser player")
            return True
        log.info("browser end blocked: no matching ended mode")
        return False
