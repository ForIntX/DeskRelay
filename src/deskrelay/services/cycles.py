"""Per-job completion policy. A browser observation can never dispatch an action."""

from collections import deque
from dataclasses import dataclass
from enum import Enum
from math import isfinite

from ..diagnostics import log
from ..i18n import tr

MODES = ("Mevcut video bitince", "Oynatma listesi bitince", "Belirlediğim sayıda video oynatılınca")
UNSUPPORTED = "Sonu doğrulanabilen sabit bir liste gerekli. Mix için video sayısını seç."
CHANGED = "Medya veya liste beklenmedik şekilde değişti. Yeniden seç."
LOST = "Medya oturumu kayboldu. Bitiş doğrulanamadı."
UNCERTAIN = "Medyanın doğal bitişi doğrulanamadı. Eylem iptal edildi."


class Mode(Enum):
    CURRENT = 0
    PLAYLIST = 1
    COUNT = 2


@dataclass(frozen=True)
class Goal:
    mode: Mode = Mode.CURRENT
    count: int = 3

    def __post_init__(self):
        if (
            not isinstance(self.mode, Mode)
            or type(self.count) is not int
            or not 1 <= self.count <= 999
        ):
            raise ValueError(tr("Video sayısı 1 ile 999 arasında olmalı."))

    def label(self):
        return (
            tr("Hedef · {n} video", n=self.count)
            if self.mode == Mode.COUNT
            else tr(MODES[self.mode.value])
        )


@dataclass(frozen=True)
class Frame:
    seq: int
    at: float
    session: str
    track: str
    event: str
    position: float
    duration: float
    rate: float
    repeat: bool = False
    playlist: str = ""
    index: int = 0
    total: int = 0
    title: str = ""

    @property
    def finite(self):
        return bool(self.playlist and 1 <= self.index <= self.total)

    @property
    def can_watch(self):
        return (
            self.event in {"playing", "pause", "waiting"}
            and self.duration > 0
            and self.position < self.duration
        )

    @property
    def status(self):
        return {"playing": "Playing", "pause": "Paused"}.get(self.event, "Buffering")


class Cycles:
    """Consume ordered events from one tab, independently of GUI polling cadence."""

    def __init__(self, first, goal):
        if not first.can_watch:
            raise RuntimeError(tr(UNCERTAIN))
        if goal.mode == Mode.PLAYLIST and not first.finite:
            raise RuntimeError(tr(UNSUPPORTED))
        self.goal = goal
        self.target = (
            first.total - first.index + 1
            if goal.mode == Mode.PLAYLIST
            else goal.count
            if goal.mode == Mode.COUNT
            else 1
        )
        self.history = deque(maxlen=48)
        self.first = self.previous = self.content = first
        self.missing_at = None
        self.completed = 0
        self.advances = 0
        self.state = "initial"
        self.transition(first.event)
        self.history.append((first, False, 0))
        log.info("media mode=%s target=%d", goal.mode.name, self.target)

    def transition(self, state):
        if self.state != state:
            log.info("browser media %s -> %s", self.state, state)
            self.state = state

    def fail(self, reason):
        self.transition("failed")
        raise RuntimeError(tr(reason))

    def observe(self, f):
        if self.state == "completed":
            return True
        if self.state == "failed":
            raise RuntimeError(tr(UNCERTAIN))
        p = self.previous
        if f.session != self.first.session:
            self.fail(CHANGED)
        if f.seq <= p.seq:
            return False
        dt = f.at - p.at
        if f.seq != p.seq + 1 or not isfinite(dt) or dt < 0:
            self.fail(LOST)
        self.previous = f
        self.history.append((f, False, self.completed))
        log.debug(
            "browser event=%s position=%.3f duration=%.3f rate=%.2f",
            f.event,
            f.position,
            f.duration,
            f.rate,
        )
        if f.event == "lost":
            if self.missing_at is None:
                self.missing_at = f.at
            if f.at - self.missing_at >= 12:
                self.fail(LOST)
        elif self.missing_at is not None:
            self.missing_at = None
            log.info("browser session recovered")
        if f.event == "manual":
            self.fail(CHANGED)
        if f.event in ("ad", "waiting", "seeking", "pause", "lost"):
            self.advances = 0
            if self.state != "transition":
                self.transition(f.event)
            return False
        if self.state == "transition" and f.event in {"ended", "loop"}:
            return False
        if self.goal.mode == Mode.PLAYLIST and (
            not f.finite
            or f.playlist != self.first.playlist
            or f.total != self.first.total
            or f.index != self.first.index + self.completed
        ):
            self.fail(CHANGED)
        if self.state == "transition":
            self.content = f
            self.advances = 0
            self.transition("playing")
            return False
        if f.track != self.content.track or abs(f.duration - self.content.duration) > min(
            0.25, 0.01 * self.content.duration
        ):
            self.fail(CHANGED)
        terminal = f.event in {"ended", "loop"}
        if dt > 4 or self.state != "playing" or p.event != "playing":
            self.advances = 0
            if terminal:
                self.fail(UNCERTAIN)
            self.transition("playing")
            return False
        delta = f.position - p.position
        tolerance = min(0.25, f.duration * 0.04)
        if f.event == "loop":
            if not (p.repeat and f.repeat and delta < 0 and f.position < f.duration * 0.25):
                self.fail(UNCERTAIN)
            delta += f.duration
        advanced = 0 < delta <= dt * max(f.rate, p.rate) + tolerance
        if terminal:
            # A real ended event or a validated loop boundary must follow
            # measured progression. No timeout, metadata change or reset suffices.
            if not self.advances or delta < 0 or delta > 0 and not advanced:
                self.fail(UNCERTAIN)
            if f.event == "ended" and abs(f.duration - f.position) > min(0.05, f.duration * 0.01):
                self.fail(UNCERTAIN)
            if f.event == "loop" and abs(delta - dt * p.rate) > tolerance:
                self.fail(UNCERTAIN)
            self.completed += 1
            self.history[-1] = (f, advanced, self.completed)
            self.advances = 0
            log.info(
                "media evidence=%s completed=%d target=%d", f.event, self.completed, self.target
            )
            self.transition("completed" if self.completed == self.target else "transition")
            return self.state == "completed"
        if advanced:
            self.advances += 1
        elif delta != 0 or dt > 1:
            self.advances = 0
        self.history[-1] = (f, advanced, self.completed)
        return False
