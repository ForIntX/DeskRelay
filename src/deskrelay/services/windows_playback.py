"""Evidence required before accepting a Windows media stop as completion."""

from ..diagnostics import failure, log
from ..i18n import tr


class SessionUnavailable(RuntimeError):
    """A read can be retried, but a gap invalidates preceding playback evidence."""


def same_track(a, b):
    # Some providers round the same duration differently on successive updates.
    return bool(
        a.track
        and a.track == b.track
        and a.duration
        and b.duration
        and abs(a.duration - b.duration) <= min(0.25, a.duration * 0.01)
    )


class WindowsPlayback:
    def __init__(self, initial, now):
        self.initial = initial
        self.reset(now)
        self.lost_at = None

    def reset(self, now):
        self.steps = 0
        self.moved_at = now

    def unavailable(self, now, error):
        failure("media read", error)
        if self.lost_at is None:
            self.lost_at = now
        self.reset(now)
        if now - self.lost_at >= 5:
            raise RuntimeError(tr("Medya oturumu kayboldu. Bitiş doğrulanamadı.")) from error

    def observe(self, previous, current, now):
        if not same_track(self.initial, current) or current.position is None:
            raise RuntimeError(tr("Seçilen medya değişti. Listeden tekrar seç."))
        if current.repeat:
            raise RuntimeError(tr("Seçilen medya döngüye alındı."))
        if (
            previous.position >= previous.duration - 0.5
            and current.position < previous.position / 2
        ):
            raise RuntimeError(tr("Medyanın doğal bitişi doğrulanamadı. Eylem iptal edildi."))
        recovered = self.lost_at is not None
        self.lost_at = None
        elapsed = now - self.moved_at
        delta = current.position - previous.position
        stamp_ok = (
            previous.updated is None
            or current.updated is None
            or current.updated > previous.updated
        )
        advancing = (
            not recovered
            and previous.status == "Playing"
            and previous.rate > 0
            and stamp_ok
            and 0 < elapsed <= 4
            and delta > 0
            and delta <= previous.rate * elapsed + 0.35
        )
        at_endpoint = (
            previous.status == "Playing"
            and previous.position == previous.duration
            and delta == 0
            and not recovered
            and elapsed <= 1.5
            and self.steps >= 3
        )
        if current.status == "Stopped" or (
            current.status == "Paused" and current.position >= current.duration
        ):
            # GSMTC has no "ended" event. A pause, disappearing session, or
            # extrapolated position is never terminal evidence.
            if (
                current.status == "Stopped"
                and current.position >= current.duration
                and self.steps >= 2
                and (
                    at_endpoint
                    or (
                        advancing
                        and abs(delta - previous.rate * elapsed) <= max(0.35, previous.rate * 0.45)
                    )
                )
            ):
                log.info("media terminal stop verified")
                return True
            raise RuntimeError(tr("Medyanın doğal bitişi doğrulanamadı. Eylem iptal edildi."))
        if (
            recovered
            or current.status != "Playing"
            or previous.status != "Playing"
            or current.rate <= 0
            or current.rate != previous.rate
        ):
            self.reset(now)
        elif delta == 0:
            if elapsed > 4:
                self.steps = 0
            if elapsed > 30:
                raise RuntimeError(tr("Oynatma konumu güncellenmiyor. Bitiş doğrulanamadı."))
        elif advancing:
            self.steps += 1
            self.moved_at = now
        else:
            log.info("media evidence reset after seek or stale timeline")
            self.reset(now)
        return False
