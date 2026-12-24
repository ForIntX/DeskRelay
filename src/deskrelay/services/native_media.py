"""Native players expose immutable samples to the UI, never COM or Apple event objects."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from math import isfinite
from threading import Event
from time import monotonic

from ..diagnostics import log
from ..i18n import tr
from .media import MediaPlayer, MediaWatch, Playback
from .windows_playback import SessionMissing, SessionUnavailable, TrackChanged, UnverifiedEnd
from .youtube_end import for_player

_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="media")


@dataclass(frozen=True)
class NativePlayer:
    service: str
    owner: str
    label: str
    track: tuple = ()

    def playback(self):
        matches = [
            sample for player, sample in read_sessions(self.service) if player.owner == self.owner
        ]
        if self.service == "windows":
            if not matches:
                raise SessionMissing(tr("Medya oturumu kayboldu. Bitiş doğrulanamadı."))
            if self.track:
                selected = [frame for frame in matches if frame.track == self.track]
                if not selected and any(not frame.track for frame in matches):
                    raise SessionUnavailable(tr("Windows medya bilgisi alınamadı."))
                if not selected and matches:
                    raise TrackChanged(tr("Seçilen medya değişti. Listeden tekrar seç."))
                if len(selected) != 1:
                    raise UnverifiedEnd(tr("Seçilen medya değişti. Listeden tekrar seç."))
                matches = selected
            if matches[0].reason == "Windows medya bilgisi alınamadı.":
                raise SessionUnavailable(tr(matches[0].reason))
            if matches[0].reason:
                raise RuntimeError(tr(matches[0].reason))
        if len(matches) != 1:
            raise RuntimeError(tr("Oynatıcı kapandı veya oturum değişti."))
        return matches[0]


def read_sessions(service):
    if service == "windows":
        from ..platforms.windows_media import sessions
    elif service == "quicktime":
        from ..platforms.macos_media import sessions
    else:
        raise ValueError(service)
    return sessions()


def entries(service):
    sessions = read_sessions(service)
    return [
        (player, sample)
        for player, sample in sessions
        if sample.can_watch or (service == "windows" and sample.status != "Stopped")
    ]


def sample(status, identity, title, position, duration, rate, repeat):
    if (
        not all(isfinite(n) for n in (position, duration, rate))
        or not 0 <= position <= duration
        or duration <= 0
    ):
        raise ValueError(tr("Medya süresi geçersiz."))
    return Playback(status, identity, title, position, duration, rate, repeat)


class BackgroundWatch:
    """Keep a single pending read per player, and never treat failed reads as completion."""

    def __init__(self, player, selected):
        self.finished = None
        self.watch = None
        self.needs_confirmation = False
        self.pending = _workers.submit(MediaWatch, player, selected)
        self.interval = 0.2 if player.service.startswith("org.mpris.") else 0.75
        self.next_read = 0
        self.cancelled = Event()

    def confirm_end(self):
        if self.needs_confirmation and not self.cancelled.is_set():
            self.finished = self.watch.player.owner
            self.needs_confirmation = False
            log.info("media end confirmed by user")

    def cancel(self):
        self.cancelled.set()
        if self.watch and self.watch.browser:
            self.watch.browser.close()
        if self.pending:
            self.pending.cancel()

    def _read(self):
        # A stop can last less than one GUI tick before autoplay. Keep sampling
        # on the worker near the boundary, yielding regularly to other players.
        until = monotonic() + 0.8
        while not self.cancelled.is_set():
            result = self.watch.poll()
            frame = self.watch.previous
            if (
                result is not None
                or self.watch.timeline is None
                or self.watch.timeline.lost_at is not None
                or frame.status != "Playing"
                or frame.rate <= 0
                or not 0 <= self.watch.remaining_seconds() <= 3 * frame.rate
                or monotonic() >= until
            ):
                return result
            self.cancelled.wait(0.06)
        return None

    def poll(self):
        if self.cancelled.is_set() or self.needs_confirmation:
            return None
        if self.finished is not None:
            return self.finished
        if self.pending is not None:
            if not self.pending.done():
                return None
            try:
                result = self.pending.result()
            except UnverifiedEnd:
                # Never promote an ambiguous transition to completion. Only
                # offer a manual decision for a previously playing final segment.
                if self.watch is None:
                    raise
                frame = self.watch.previous
                rem = self.watch.remaining_seconds()
                if frame.status not in ("Playing", "Paused") or not (
                    0 <= frame.duration - frame.position <= min(3 * frame.rate, frame.duration * 0.1)
                    or 0 <= rem <= min(3 * max(frame.rate, 1), frame.duration * 0.1)
                ):
                    raise
                self.pending = None
                if self.watch.browser:
                    self.watch.browser.close()
                self.needs_confirmation = True
                log.info("media end unverified; waiting for user confirmation")
                return None
            self.pending = None
            if self.watch is None:
                self.watch = result
                if isinstance(result.player, (MediaPlayer, NativePlayer)):
                    result.browser = for_player(result.player, result.previous)
            else:
                self.finished = result
                if result is not None and self.watch.browser:
                    self.watch.browser.close()
                delay = self.interval
                frame = self.watch.previous
                rem = self.watch.remaining_seconds()
                if (
                    self.watch.timeline
                    and frame.status == "Playing"
                    and frame.rate > 0
                    and 0 <= rem <= 4 * frame.rate
                ):
                    delay = 0 if rem <= 3 * frame.rate else 0.2
                if self.watch.timeline and self.watch.timeline.lost_at is not None:
                    delay = min(2, max(delay, (monotonic() - self.watch.timeline.lost_at) * 0.8))
                self.next_read = monotonic() + delay
                if result is not None or delay:
                    return result
        if monotonic() >= self.next_read:
            self.pending = _workers.submit(self._read)
        return None
