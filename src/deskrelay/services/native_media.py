"""Native players expose immutable samples to the UI, never COM or Apple event objects."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from math import isfinite
from time import monotonic

from ..i18n import tr
from .media import MediaWatch, Playback
from .windows_playback import SessionUnavailable

_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="media")


@dataclass(frozen=True)
class NativePlayer:
    service: str
    owner: str
    label: str

    def playback(self):
        matches = [
            sample for player, sample in read_sessions(self.service) if player.owner == self.owner
        ]
        if self.service == "windows":
            if not matches:
                raise SessionUnavailable(tr("Medya oturumu kayboldu. Bitiş doğrulanamadı."))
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
        self.pending = _workers.submit(MediaWatch, player, selected)
        self.next_read = 0

    def poll(self):
        if self.finished is not None:
            return self.finished
        if self.pending is not None:
            if not self.pending.done():
                return None
            result = self.pending.result()
            self.pending = None
            if self.watch is None:
                self.watch = result
            else:
                self.finished = result
                self.next_read = monotonic() + 0.75
                return result
        if monotonic() >= self.next_read:
            self.pending = _workers.submit(self.watch.poll)
        return None
