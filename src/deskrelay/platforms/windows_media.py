"""Read Windows system media sessions on a worker thread."""

import asyncio
import sys
from collections import Counter
from dataclasses import replace
from datetime import datetime

from ..diagnostics import failure, log
from ..i18n import tr
from ..services.media import Playback
from ..services.native_media import NativePlayer, sample
from ..services.windows_playback import SessionUnavailable


def snapshot(session, metadata):
    info = session.get_playback_info()
    timeline = session.get_timeline_properties()
    if not info or not timeline or not metadata or not metadata.title:
        return unavailable(session.source_app_user_model_id, "Windows medya bilgisi alınamadı.")
    status = info.playback_status.name.title()
    if status not in ("Playing", "Paused", "Stopped"):
        return None
    app = session.source_app_user_model_id
    title = metadata.title
    duration = (timeline.end_time - timeline.start_time).total_seconds()
    position = (timeline.position - timeline.start_time).total_seconds()
    if duration > 0 and duration < position <= duration + 0.1:
        position = duration
    if -0.1 <= position < 0:
        position = 0
    rate = info.playback_rate
    track = (app, title, metadata.artist, metadata.album_title, metadata.track_number)
    if status == "Stopped" and duration == 0 and position >= 0:
        # Preserve the reported position. Only a bound watcher with a known
        # duration can validate this terminal frame.
        duration = None
        build = Playback
    else:
        build = sample
    playback = build(
        status,
        track,
        title,
        position,
        duration,
        1.0 if rate is None else rate,
        bool(info.auto_repeat_mode),
    )
    updated = getattr(timeline, "last_updated_time", None)
    if isinstance(updated, datetime):
        playback = replace(playback, updated=updated.timestamp())
    log.debug(
        "media state=%s position=%.3f duration=%.3f rate=%.2f repeat=%s",
        status,
        position,
        duration,
        playback.rate,
        playback.repeat,
    )
    return NativePlayer("windows", app, app, playback.track), playback


def unavailable(app, reason):
    return NativePlayer("windows", app, app), Playback(
        "Unavailable", (), app, None, None, 0, False, reason=reason
    )


async def collect(manager):
    # Session order can change between polls. Only a unique media identity
    # within the application can be followed without binding to a list index.
    snapshots = []
    for session in manager.get_sessions():
        try:
            app = session.source_app_user_model_id
        except (OSError, RuntimeError) as error:
            failure("media identity", error)
            continue
        if not app:
            continue
        try:
            item = snapshot(session, await session.try_get_media_properties_async())
        except (OSError, RuntimeError, ValueError, TypeError, OverflowError) as error:
            failure("media snapshot", error)
            item = unavailable(app, "Windows medya bilgisi alınamadı.")
        if item:
            snapshots.append(item)
    counts = Counter((player.owner, frame.track) for player, frame in snapshots)
    result = []
    for player, frame in snapshots:
        key = player.owner, frame.track
        if counts[key] > 1:
            reason = "Bu oynatıcıdaki aynı başlıklı oturumlar ayırt edilemiyor."
            result.append((player, replace(frame, reason=reason)))
            counts[key] = 0
        elif counts[key]:
            result.append((player, frame))
    return result


async def read():
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager

    manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
    return await collect(manager)


def sessions():
    if sys.version_info < (3, 11):
        raise RuntimeError(tr("Windows medya takibi için Python 3.11 veya üstü gerekir."))
    from winrt.runtime import ApartmentType, init_apartment, uninit_apartment

    init_apartment(ApartmentType.MULTI_THREADED)
    try:
        return asyncio.run(asyncio.wait_for(read(), timeout=4))
    except (OSError, TimeoutError, RuntimeError) as error:
        failure("media sessions", error)
        raise SessionUnavailable(tr("Windows medya bilgisi alınamadı.")) from error
    finally:
        uninit_apartment()


def check_runtime():
    # Projections returned by WinRT may be imported dynamically by the runtime.
    from winrt.windows.foundation import AsyncStatus
    from winrt.windows.foundation.collections import IVectorView
    from winrt.windows.media import MediaPlaybackAutoRepeatMode
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
    from winrt.windows.storage.streams import IRandomAccessStreamReference

    return (
        AsyncStatus,
        IVectorView,
        MediaPlaybackAutoRepeatMode,
        GlobalSystemMediaTransportControlsSessionManager,
        IRandomAccessStreamReference,
    )
