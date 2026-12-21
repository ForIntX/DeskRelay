import time
from contextlib import closing
from dataclasses import dataclass

from ..i18n import tr
from .windows_playback import SessionUnavailable, WindowsPlayback, same_track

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

    @classmethod
    def from_properties(cls, properties):
        metadata = properties.get("Metadata", {})
        track_id = metadata.get("mpris:trackid")
        title = str(metadata.get("xesam:title", "")).strip()
        url = metadata.get("xesam:url", "")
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
        )

    @property
    def can_watch(self):
        return (
            self.status in ("Playing", "Paused")
            and bool(self.track)
            and self.duration is not None
            and self.position is not None
            and self.position < self.duration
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
                except (RuntimeError, OSError, ValueError, TypeError, KeyError):
                    continue
    return items


class MediaWatch:
    def __init__(self, player, selected, now=time.monotonic):
        self.player = player
        self.now = now
        self.previous = player.playback()
        self.windows = (
            WindowsPlayback(self.previous, self.now()) if player.service == "windows" else None
        )
        if not (
            same_track(selected, self.previous)
            if self.windows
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

        try:
            sample = self.player.playback()
        except SessionUnavailable as error:
            if not self.windows:
                raise
            self.windows.unavailable(self.now(), error)
            return None
        now = self.now()
        if self.windows:
            self.finished = self.windows.observe(self.previous, sample, now)
            self.previous = sample
            return self.player.owner if self.finished else None
        previous = self.previous
        same_track = sample.track == previous.track and sample.duration == previous.duration
        if same_track and sample.repeat:
            raise RuntimeError(tr("Seçilen medya döngüye alındı."))
        reached_end = (
            same_track
            and sample.status in ("Paused", "Stopped")
            and sample.position is not None
            and sample.position >= sample.duration
        )

        # Chromium clears the title, length and position when playback ends.
        # Compare the stopped state with the last advancing position on the same session.
        chromium_stopped = (
            self.player.service.startswith(MPRIS + ".chromium.")
            and sample.status == "Stopped"
            and not sample.track
            and sample.duration is None
            and previous.status == "Playing"
            and self.advanced
            and previous.rate > 0
        )
        if chromium_stopped:
            elapsed = now - self.previous_time
            time_to_end = (previous.duration - previous.position) / previous.rate
            reached_end = 0 <= time_to_end <= elapsed + 0.12 and elapsed <= 0.65

        if reached_end:
            self.finished = True
            return self.player.owner
        if not same_track or sample.status == "Stopped" or sample.position is None:
            raise RuntimeError(tr("Medya sona ulaştığı doğrulanmadan oynatma durdu veya değişti."))

        if sample.status != "Playing" or previous.status != "Playing":
            self.advanced = False
        elif sample.position != previous.position:
            self.advanced = 0 < sample.position - previous.position <= 1.25 * max(previous.rate, 1)
        self.previous = sample
        self.previous_time = now
        return None
