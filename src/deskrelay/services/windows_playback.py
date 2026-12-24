"""Corroborate terminal observations from GSMTC and MPRIS."""

import time

from ..diagnostics import failure, log
from ..i18n import tr


class UnverifiedEnd(RuntimeError):
    """A terminal transition without evidence of natural completion."""


class TrackChanged(UnverifiedEnd):
    """The player switched from the selected media identity to another track."""


class SessionUnavailable(RuntimeError):
    """A read can be retried, but a gap invalidates preceding playback evidence."""


class SessionMissing(SessionUnavailable):
    """The session list was read successfully but the selected player is gone."""


def same_track(a, b):
    # Some providers round the same duration differently on successive updates.
    return bool(
        a.track
        and a.track == b.track
        and a.duration
        and b.duration
        and abs(a.duration - b.duration) <= min(0.25, a.duration * 0.01)
    )


class TimelineEvidence:
    def __init__(self, initial, now, *, edge=False, wall_time=time.time):
        self.edge = edge
        self.seeking = False
        self.initial = initial
        self.wall_time = wall_time
        self.lost_at = None
        self.reached_end_at = None
        self.endpoint_latched = False
        self.anchor_pos = float(initial.position or 0.0)
        self.anchor_rate = (
            float(initial.rate)
            if initial.status == "Playing" and initial.rate > 0
            else 0.0
        )
        self.extrapolated_age = 0.0
        if (
            initial.status == "Playing"
            and initial.rate > 0
            and initial.updated is not None
            and initial.duration
        ):
            age = self.wall_time() - initial.updated
            if -0.5 <= age <= (initial.duration - self.anchor_pos) / initial.rate + 1.5:
                self.extrapolated_age = max(0.0, age)
        self.anchor_at = now - self.extrapolated_age
        self.last_at = now
        self.reset(now)

    @staticmethod
    def endpoint_tolerance(duration):
        return min(0.5, max(0.35, duration * 0.01), duration * 0.2)

    @staticmethod
    def end_window(duration, rate):
        return min(max(2.0, 2.5 * max(rate, 1.0)), max(0.5, duration * 0.25))

    def reset(self, now):
        self.steps = 0
        self.played = 0.0
        self.moved_at = now
        self.anchor_at = now
        self.extrapolated_age = 0.0

    def estimated_position(self, now):
        if self.anchor_rate > 0 and self.lost_at is None:
            raw = self.anchor_pos + max(0.0, now - self.anchor_at) * self.anchor_rate
            if self.extrapolated_age > 0 and raw > self.initial.duration + max(
                3.0, 2.5 * self.anchor_rate
            ):
                self.extrapolated_age = 0.0
                self.anchor_at = now
                raw = self.anchor_pos
            return min(self.initial.duration, raw)
        return min(self.initial.duration, self.anchor_pos)

    def remaining(self, now):
        return max(0.0, self.initial.duration - self.estimated_position(now))

    def has_progress(self):
        if self.seeking:
            return (
                self.steps >= 2
                or (self.steps >= 1 and self.played >= 0.2)
                or self.played >= 0.45
            )
        return self.steps >= 1 or self.played >= 0.15

    def in_end_window(self, now):
        if self.reached_end_at is not None and 0 <= now - self.reached_end_at <= 15.0:
            return True
        if not self.has_progress():
            return False
        if self.lost_at is not None and not self.endpoint_latched:
            return False
        return (
            self.initial.duration - self.estimated_position(now)
        ) <= self.end_window(self.initial.duration, self.anchor_rate)

    def complete_on_transition(self, now, *, player_alive=True):
        if player_alive and self.in_end_window(now):
            log.info("media end verified on transition")
            return True
        return False

    def unavailable(self, now, error):
        if self.lost_at is None:
            failure("media read", error)
            self.anchor_pos = self.estimated_position(now)
            self.anchor_rate = 0.0
            self.extrapolated_age = 0.0
            self.lost_at = now
        self.steps = 0
        self.played = 0.0
        self.moved_at = now
        if not self.endpoint_latched:
            self.reached_end_at = None
        if now - self.lost_at >= 5:
            self.reached_end_at = None
            self.endpoint_latched = False
            if self.edge:
                raise UnverifiedEnd(
                    tr("Edge bitişi bildirmedi. YouTube için Bağlantıyla aç seçeneğini kullan.")
                ) from error
            raise UnverifiedEnd(tr("Medya oturumu kayboldu. Bitiş doğrulanamadı.")) from error

    def _reanchor(self, position, status, rate, now):
        self.lost_at = None
        self.seeking = True
        self.reached_end_at = None
        self.endpoint_latched = False
        self.steps = 0
        self.played = 0.0
        self.extrapolated_age = 0.0
        self.anchor_pos = position
        self.anchor_at = now
        self.anchor_rate = rate if status == "Playing" and rate > 0 else 0.0
        self.last_at = now
        self.moved_at = now

    def observe(self, previous, current, now, *, player_alive=True, browser_paused=False):
        log.debug(
            "timeline state=%s position=%s duration=%s rate=%s",
            current.status,
            current.position,
            current.duration,
            current.rate,
        )
        if current.repeat:
            raise RuntimeError(tr("Seçilen medya döngüye alındı."))
        if current.track and self.initial.track != current.track:
            if self.complete_on_transition(now, player_alive=player_alive):
                return True
            raise TrackChanged(
                tr(
                    "Video değişti. Edge bitişi doğrulamadı. YouTube için Bağlantıyla aç seçeneğini kullan."
                )
                if self.edge
                else tr("Seçilen medya değişti. Listeden tekrar seç.")
            )
        if current.status == "Stopped" and (
            not current.track or not current.duration or current.position is None
        ):
            if self.complete_on_transition(now, player_alive=player_alive):
                return True
            raise UnverifiedEnd(tr("Oynatıcı bitiş bilgisini paylaşmadı. Eylem uygulanmadı."))
        if not same_track(self.initial, current) or current.position is None:
            if (
                current.duration is not None
                and not same_track(self.initial, current)
                and self.complete_on_transition(now, player_alive=player_alive)
            ):
                return True
            raise UnverifiedEnd(tr("Oynatıcı bitiş bilgisini paylaşmadı. Eylem uygulanmadı."))

        # A backward seek invalidates prior advancement, not the selected job.
        # An unmarked reset to zero at a possible loop boundary is ambiguous.
        if current.position < previous.position and current.status in ("Playing", "Paused"):
            if (
                current.position == 0
                and previous.position >= previous.duration - min(0.5, previous.duration * 0.1)
                and not self.edge
                and current.updated is None
            ):
                raise RuntimeError(tr("Medyanın doğal bitişi doğrulanamadı. Eylem iptal edildi."))
            micro_jitter = (
                previous.position - current.position <= 0.5
                and (current.status != "Playing" or current.rate <= 0 or previous.rate <= 0)
            )
            if not micro_jitter:
                self._reanchor(current.position, current.status, current.rate, now)
                log.info("media seek backward; fresh progress required")
                return False

        est_before = self.estimated_position(now)
        dt = max(0.0, now - self.last_at)
        max_rate = max(previous.rate, current.rate, 1.0)
        if current.position - est_before > max(1.5, 1.75 * max_rate):
            if current.status == "Stopped":
                raise UnverifiedEnd(
                    tr("Medyanın doğal bitişi doğrulanamadı. Eylem iptal edildi.")
                )
            self._reanchor(current.position, current.status, current.rate, now)
            log.info("media evidence reset after seek or stale timeline")
            return False

        recovered = self.lost_at is not None
        if recovered:
            log.info("media session recovered")
        self.lost_at = None
        stamp_ok = (
            previous.updated is None
            or current.updated is None
            or current.updated > previous.updated
        )
        if not recovered and previous.status == "Playing" and previous.rate > 0 and 0 < dt <= 5.0:
            if current.position > previous.position:
                if stamp_ok:
                    self.steps += 1
                    self.played += dt
                    self.moved_at = now
                    self.extrapolated_age = 0.0
                    self.anchor_pos = current.position
                    self.anchor_at = now
                else:
                    self.steps = 0
                    self.played = 0.0
                    self.reached_end_at = None
                    self.endpoint_latched = False
            else:
                self.played += dt
            if self.seeking and self.has_progress():
                self.seeking = False

        if current.status == "Playing" and current.rate > 0:
            if (
                previous.status != "Playing"
                or previous.rate <= 0
                or current.rate != previous.rate
                or recovered
            ):
                self.anchor_pos = current.position
                self.anchor_at = now
                self.extrapolated_age = 0.0
            self.anchor_rate = current.rate
        else:
            self.anchor_pos = (
                max(current.position, est_before)
                if current.position == previous.position
                else current.position
            )
            self.anchor_rate = 0.0
        self.last_at = now

        ep_tol = self.endpoint_tolerance(current.duration)
        at_ep = 0 <= current.duration - current.position <= ep_tol
        est_now = self.estimated_position(now)
        if not recovered and stamp_ok and self.has_progress():
            if at_ep and (current.status in ("Paused", "Stopped") or current.rate == 0):
                self.endpoint_latched = True
                self.reached_end_at = now
            elif (current.duration - est_now) <= self.end_window(current.duration, max_rate):
                self.reached_end_at = now

        if current.status == "Stopped":
            if (
                not recovered
                and stamp_ok
                and self.has_progress()
                and (at_ep or (current.duration - est_now) <= ep_tol)
            ):
                log.info("media terminal stop verified")
                return True
            if self.edge:
                raise UnverifiedEnd(
                    tr("Edge bitişi bildirmedi. YouTube için Bağlantıyla aç seçeneğini kullan.")
                )
            raise UnverifiedEnd(tr("Medyanın doğal bitişi doğrulanamadı. Eylem iptal edildi."))

        if current.status == "Paused" and at_ep:
            if not recovered and stamp_ok and self.has_progress():
                if browser_paused:
                    return False
                log.info("media terminal pause verified")
                return True
            if not self.has_progress() and current.position >= current.duration and not self.edge:
                raise UnverifiedEnd(tr("Medyanın doğal bitişi doğrulanamadı. Eylem iptal edildi."))
        return False
