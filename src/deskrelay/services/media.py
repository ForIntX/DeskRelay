import time
from contextlib import closing
from dataclasses import dataclass, replace
from math import isfinite

from ..diagnostics import failure, log
from ..i18n import tr
from .windows_playback import (
    SessionMissing,
    SessionUnavailable,
    TimelineEvidence,
    TrackChanged,
    UnverifiedEnd,
    same_track,
)

MPRIS = "org.mpris.MediaPlayer2"
PLAYER = MPRIS + ".Player"
OBJECT_PATH = "/org/mpris/MediaPlayer2"
POLL_MS = 200
NO_TRACK = OBJECT_PATH + "/TrackList/NoTrack"


@dataclass(frozen=True)
class Playback:
    status: str
    track: tuple
    title: str
    position: float | None
    duration: float | None
    rate: float
    repeat: bool
    updated: float | None = None
    reason: str = ""
    youtube_id: str = ""

    @classmethod
    def from_properties(cls, properties):
        metadata = properties.get("Metadata", {})
        track_id = metadata.get("mpris:trackid")
        title = str(metadata.get("xesam:title", "")).strip()
        url = metadata.get("xesam:url", "")
        # Some browsers omit the MPRIS object path. A canonical YouTube ID
        # still identifies a video without persisting query or sharing tokens.
        video = ""
        if isinstance(url, str) and url:
            from .youtube import video_id

            try:
                video = video_id(url)
            except ValueError:
                video = ""
            else:
                url = "youtube:" + video
                if not track_id:
                    track_id = url
        length = metadata.get("mpris:length", 0)
        duration = length / 1_000_000 if 0 < length < 2**63 - 1 else None
        position = properties.get("Position")
        return cls(
            str(properties.get("PlaybackStatus", "")),
            (track_id, url, title) if track_id and track_id != NO_TRACK else (),
            title,
            position / 1_000_000 if position is not None and position >= 0 else None,
            duration,
            float(properties.get("Rate", 1)),
            properties.get("LoopStatus") == "Track",
            youtube_id=video,
        )

    @property
    def can_watch(self):
        return (
            not self.reason
            and self.status in ("Playing", "Paused")
            and bool(self.track)
            and self.duration is not None
            and self.position is not None
            and all(isfinite(n) for n in (self.position, self.duration, self.rate))
            and 0 <= self.position < self.duration
            and self.rate >= 0
            and not self.repeat
        )


def request(bus, message):
    from jeepney.low_level import MessageType

    result = bus.send_and_get_reply(message, timeout=0.6)
    if result.header.message_type == MessageType.error:
        raise RuntimeError(tr("Oynatıcı yanıt vermedi."))
    return result.body[0]


class MediaPlayer:
    def __init__(self, service, owner):
        self.service = service
        self.owner = owner

    def playback(self):
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        address = DBusAddress(
            OBJECT_PATH, bus_name=self.owner, interface="org.freedesktop.DBus.Properties"
        )
        with closing(open_dbus_connection()) as bus:
            values = request(bus, new_method_call(address, "GetAll", "s", (PLAYER,)))
        props = {key: value for key, (_, value) in values.items()}
        props["Metadata"] = {key: value for key, (_, value) in props.get("Metadata", {}).items()}
        return Playback.from_properties(props)


def read_media_entries():
    from jeepney import message_bus
    from jeepney.io.blocking import open_dbus_connection

    items = []
    with closing(open_dbus_connection()) as bus:
        for service in request(bus, message_bus.ListNames()):
            if service.startswith(MPRIS + "."):
                try:
                    owner = request(bus, message_bus.GetNameOwner(service))
                    player = MediaPlayer(service, owner)
                    sample = player.playback()
                    if sample.status in ("Playing", "Paused"):
                        items.append((player, sample))
                except (RuntimeError, OSError, ValueError, TypeError, KeyError) as error:
                    failure("mpris scan", error)
                    continue
    return items


def is_edge(player):
    owner = str(player.owner).casefold()
    return player.service == "windows" and owner.startswith(
        ("msedge", "microsoft.microsoftedge", "microsoftedge")
    )


def _bind_player_liveness(player):
    """Return a callable indicating whether the player process is still running."""
    from ..core.jobs import process_state

    if isinstance(player, MediaPlayer):
        try:
            from jeepney import message_bus
            from jeepney.io.blocking import open_dbus_connection

            with closing(open_dbus_connection()) as bus:
                pid = request(bus, message_bus.GetConnectionUnixProcessID(player.owner))
            started = process_state(pid)
        except (RuntimeError, OSError, ValueError, TypeError, ImportError):
            pid = started = None

        if pid is not None and started is not None:
            def linux_alive():
                try:
                    return process_state(pid) == started
                except RuntimeError:
                    return True

            return linux_alive
        return lambda: True

    if player.service == "windows" and type(player).__name__ == "NativePlayer":
        owner = str(player.owner).casefold()
        stems = tuple(
            stem
            for stem in ("msedge", "chrome", "firefox", "brave", "vivaldi", "opera", "vlc", "mpv")
            if stem in owner
        )
        if stems:
            try:
                import psutil

                tracked = [
                    (p.pid, p.info["create_time"])
                    for p in psutil.process_iter(["pid", "name", "create_time"])
                    if p.info["name"]
                    and p.info["create_time"]
                    and any(stem in p.info["name"].casefold() for stem in stems)
                ]
            except (OSError, RuntimeError, ImportError):
                tracked = []

            if tracked:
                def windows_alive():
                    for pid, started in tracked:
                        try:
                            if process_state(pid) == started:
                                return True
                        except RuntimeError:
                            return True
                    return False

                return windows_alive

    return lambda: True


class MediaWatch:
    def __init__(self, player, selected, now=time.monotonic):
        self.browser = None
        self.player = player
        self.now = now
        self._player_alive = _bind_player_liveness(player)
        for attempt in range(3):
            try:
                self.previous = player.playback()
                break
            except SessionUnavailable:
                if attempt == 2:
                    raise
                time.sleep(0.2)
        self.timeline = (
            TimelineEvidence(self.previous, self.now(), edge=is_edge(player))
            if player.service == "windows" or player.service.startswith(MPRIS + ".")
            else None
        )
        if not (
            same_track(selected, self.previous)
            if self.timeline
            else self.previous.track == selected.track
            and self.previous.duration == selected.duration
        ):
            raise RuntimeError(tr("Seçilen medya değişti. Listeden tekrar seç."))
        if not self.previous.can_watch:
            raise RuntimeError(
                tr("Bu medyanın bitişi izlenemiyor. Videoyu oynatıp listeden tekrar seç.")
            )
        self.previous_time = self.now()
        self.advanced = False
        self.finished = False

    def poll(self):
        if self.finished:
            return self.player.owner

        if self.browser:
            self.browser.bind(self.previous, self.now())
        try:
            return self._poll()
        except UnverifiedEnd:
            if self._browser_ended():
                return self.player.owner
            raise

    def remaining_seconds(self):
        if self.timeline:
            return self.timeline.remaining(self.timeline.last_at)
        if self.previous.duration is not None and self.previous.position is not None:
            return max(0.0, self.previous.duration - self.previous.position)
        return float("inf")

    def _browser_ended(self):
        if self.browser and self.browser.ended(self.timeline, self.previous, self.now()):
            self.finished = True
            return True
        return False

    def _transition_complete(self):
        if not self.timeline:
            return False
        if self.browser and self.browser.blocks_inferred_end():
            return False
        if self.timeline.complete_on_transition(self.now(), player_alive=self._player_alive()):
            self.finished = True
            return True
        return False

    def _poll(self):
        try:
            sample = self.player.playback()
        except TrackChanged:
            if self._browser_ended() or self._transition_complete():
                return self.player.owner
            raise
        except (SessionUnavailable, TimeoutError, OSError) as error:
            if not self.timeline:
                raise
            if isinstance(error, SessionMissing) and (
                self._browser_ended() or self._transition_complete()
            ):
                return self.player.owner
            if self.browser:
                self.browser.reset_progress()
            self.timeline.unavailable(self.now(), error)
            return None
        except RuntimeError:
            if not self.timeline or not self.player.service.startswith(MPRIS + "."):
                raise
            if not self._player_alive():
                raise UnverifiedEnd(tr("Medya oturumu kayboldu. Bitiş doğrulanamadı."))
            if self._browser_ended() or self._transition_complete():
                return self.player.owner
            raise
        now = self.now()
        if sample.status != self.previous.status or sample.rate != self.previous.rate:
            log.info("media state=%s speed=%s", sample.status, sample.rate)
        if self.timeline:
            if sample.status != "Stopped" and (
                not sample.track or not sample.duration or sample.position is None
            ):
                self.timeline.unavailable(now, SessionUnavailable())
                return None
            if (
                sample.status == "Stopped"
                and (not sample.track or sample.duration is None or sample.position is None)
                and self._browser_ended()
            ):
                return self.player.owner
            # A provider can clear the length on stop while retaining both
            # the selected identity and the measured final position. Never
            # reconstruct a missing position or identify a video by time.
            if (
                sample.status == "Stopped"
                and sample.track == self.timeline.initial.track
                and sample.duration is None
                and sample.position == self.timeline.initial.duration
            ):
                sample = replace(sample, duration=self.timeline.initial.duration)
            if (
                sample.status == "Paused"
                and not sample.repeat
                and same_track(self.timeline.initial, sample)
                and sample.position >= self.previous.position
                and 0 <= sample.duration - sample.position <= min(0.25, sample.duration * 0.01)
                and self._browser_ended()
            ):
                return self.player.owner
            if (
                self.browser and sample.status == "Playing" and not sample.repeat
                and same_track(self.previous, sample)
                and sample.position == self.previous.position
                and sample.rate == self.previous.rate and sample.updated == self.previous.updated
                and self.browser.refresh(sample, now)
                and now - self.timeline.moved_at > 20
            ):
                # Keep a verified playing session alive without inventing progress.
                self.timeline.reset(now)
            browser_mode = (
                self.browser.mode_for_bound()
                if (
                    self.browser
                    and sample.status == "Paused"
                    and sample.duration
                    and sample.position is not None
                    and 0
                    <= sample.duration - sample.position
                    <= self.timeline.endpoint_tolerance(sample.duration)
                )
                else None
            )
            if browser_mode == "ended-mode":
                self.finished = True
                return self.player.owner
            self.finished = self.timeline.observe(
                self.previous,
                sample,
                now,
                player_alive=self._player_alive(),
                browser_paused=(browser_mode == "paused-mode"),
            )
            self.previous = sample
            return self.player.owner if self.finished else None
        previous = self.previous
        matches_track = (
            sample.track == previous.track
            and sample.duration
            and abs(sample.duration - previous.duration) <= 0.05
        )
        if matches_track and sample.repeat:
            raise RuntimeError(tr("Seçilen medya döngüye alındı."))
        reached_end = (
            matches_track
            and sample.status in ("Paused", "Stopped")
            and sample.position is not None
            and sample.position >= sample.duration
        )

        if reached_end:
            self.finished = True
            return self.player.owner
        if not matches_track or sample.status == "Stopped" or sample.position is None:
            raise RuntimeError(tr("Medya sona ulaştığı doğrulanmadan oynatma durdu veya değişti."))

        if sample.status != "Playing" or previous.status != "Playing":
            self.advanced = False
        elif sample.position != previous.position:
            self.advanced = 0 < sample.position - previous.position <= 1.25 * max(previous.rate, 1)
        self.previous = sample
        self.previous_time = now
        return None
