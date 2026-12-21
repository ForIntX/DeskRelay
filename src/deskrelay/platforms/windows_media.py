"""Read Windows system media sessions on a worker thread."""

import asyncio
import sys
from collections import Counter

from ..i18n import tr
from ..services.native_media import NativePlayer, sample


def snapshot(session, metadata):
    info = session.get_playback_info()
    timeline = session.get_timeline_properties()
    if not info or not timeline or not metadata or not metadata.title:
        return None
    status = info.playback_status.name.title()
    if status not in ("Playing", "Paused", "Stopped"):
        return None
    app = session.source_app_user_model_id
    title = metadata.title
    duration = (timeline.end_time - timeline.start_time).total_seconds()
    position = (timeline.position - timeline.start_time).total_seconds()
    playback = sample(
        status,
        (app, title, metadata.artist, metadata.album_title, metadata.track_number),
        title,
        position,
        duration,
        info.playback_rate or 1.0,
        bool(info.auto_repeat_mode),
    )
    return NativePlayer("windows", app, app), playback


async def collect(manager):
    sessions = list(manager.get_sessions())
    counts = Counter(s.source_app_user_model_id for s in sessions)
    result = []
    for session in sessions:
        app = session.source_app_user_model_id
        # An application can publish multiple indistinguishable browser tabs.
        if not app or counts[app] != 1:
            continue
        try:
            item = snapshot(session, await session.try_get_media_properties_async())
        except (OSError, RuntimeError, ValueError):
            continue
        if item:
            result.append(item)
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
    finally:
        uninit_apartment()


def check_runtime():
    # Projections returned by WinRT may be imported dynamically by the runtime.
    from winrt.windows.foundation import AsyncStatus
    from winrt.windows.foundation.collections import IVectorView
    from winrt.windows.media import MediaPlaybackAutoRepeatMode
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
    from winrt.windows.storage.streams import IRandomAccessStreamReference

    return (AsyncStatus, IVectorView, MediaPlaybackAutoRepeatMode,
            GlobalSystemMediaTransportControlsSessionManager, IRandomAccessStreamReference)
