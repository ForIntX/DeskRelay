"""In-process playback samples for the optional single-video player."""

import json
import math
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass
from threading import Lock

from ..i18n import tr
from .cycles import CHANGED, LOST, Cycles, Frame, Mode
from .progress import duration, media_progress

EVENTS = {"playing", "pause", "waiting", "seeking", "ad", "manual", "ended", "loop", "lost"}
FIELDS = {
    "track",
    "event",
    "position",
    "duration",
    "rate",
    "repeat",
    "playlist",
    "index",
    "total",
    "title",
    "tab",
    "seq",
    "at",
}


def decode(data, session):
    raw = json.loads(data)
    if not isinstance(raw, dict) or raw.keys() != FIELDS:
        raise ValueError("schema")
    tab = raw.pop("tab")
    if (
        any(type(n) is not int for n in (tab, raw["seq"], raw["index"], raw["total"]))
        or not 0 <= tab < 2**31
    ):
        raise ValueError("index")
    if any(
        type(raw[k]) not in (int, float) or not math.isfinite(raw[k])
        for k in ("position", "duration", "rate", "at")
    ):
        raise ValueError("timeline")
    f = Frame(session=session, **raw)
    if not (
        f.event in EVENTS
        and 0 < f.seq < 2**53
        and 0 <= f.position <= f.duration <= 604800
        and 0.0625 <= f.rate <= 16
        and type(f.repeat) is bool
        and re.fullmatch("[a-zA-Z0-9_-]{1,96}", f.track)
        and re.fullmatch("[a-zA-Z0-9_-]{0,96}", f.playlist)
        and (f.index == f.total == 0 or f.finite and f.total <= 10000)
        and isinstance(f.title, str)
        and len(f.title) <= 160
        and all(c.isprintable() for c in f.title)
    ):
        raise ValueError("invalid frame")
    return tab, f


class Channel:
    def __init__(self):
        self.id = secrets.token_hex(12)
        self.frames = deque(maxlen=64)
        self.tab = None
        self.link = False
        self.closed = False
        self.lock = Lock()

    def receive(self, data):
        tab, f = decode(data, self.id)
        if abs(time.monotonic() - f.at) > 4:
            raise ValueError("expired observation")
        with self.lock:
            if self.tab is not None and self.tab != tab:
                raise ValueError("tab changed")
            self.tab = tab
            if not self.frames or self.frames[-1].seq < f.seq:
                self.frames.append(f)

    def read(self):
        with self.lock:
            return tuple(self.frames)


@dataclass(frozen=True)
class BrowserPlayer:
    channel: Channel
    service = "browser"

    @property
    def owner(self):
        return self.channel.id

    @property
    def label(self):
        return "YouTube · DeskRelay"


class BrowserWatch:
    def __init__(self, player, selected, goal):
        self.player = player
        if player.channel.link and goal.mode != Mode.CURRENT:
            raise RuntimeError(tr("Bağlantıyla tek video izlenebilir."))
        current = player.channel.read()[-1]
        if (
            (current.session, current.track, current.playlist, current.index)
            != (selected.session, selected.track, selected.playlist, selected.index)
            or current.total != selected.total
            or player.channel.closed
            or time.monotonic() - current.at > 8
        ):
            raise RuntimeError(tr(CHANGED))
        self.machine = Cycles(current, goal)
        self.previous = current
        self.finished = False

    def poll(self):
        if self.finished:
            return self.player.owner
        frames = self.player.channel.read()
        now = time.monotonic()
        for frame in frames:
            if frame.seq <= self.previous.seq:
                continue
            if now - frame.at > 8:
                self.machine.fail(LOST)
            if self.machine.observe(frame):
                self.finished = True
                return self.player.owner
            self.previous = frame
        if self.player.channel.closed or now - self.previous.at > 15:
            self.machine.fail(LOST)
        return None

    def progress(self):
        m = self.machine
        f = self.previous
        info = tr(
            "{n}/{total} video · {left} kaldı",
            n=m.completed,
            total=m.target,
            left=m.target - m.completed,
        )
        if m.goal.mode == Mode.PLAYLIST:
            info += f" · {m.first.playlist} [{m.first.index + m.completed}/{m.first.total}]"
        if m.state == "playing":
            return f"{info} · {duration(f.position)}/{duration(f.duration)} · {f.rate:g}× · {media_progress(f)} · {f.title}"
        return (
            info
            + " · "
            + tr(
                {
                    "transition": "Sonraki video bekleniyor",
                    "ad": "Reklam",
                    "waiting": "Yükleniyor",
                    "seeking": "Konum değişiyor",
                    "pause": "Duraklatıldı",
                    "lost": "Medya oturumu bekleniyor.",
                }.get(m.state, "Tamamlandı")
            )
        )


_channels = {}
_lock = Lock()


def entries():
    with _lock:
        channels = list(_channels.values())
    result = []
    for channel in channels:
        frames = channel.read()
        if (
            frames
            and not channel.closed
            and time.monotonic() - frames[-1].at <= 8
            and frames[-1].can_watch
        ):
            result.append((BrowserPlayer(channel), frames[-1]))
    return result
