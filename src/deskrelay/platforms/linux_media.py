"""Read-only browser hints when Linux doesn't expose a full player session."""

import json
import re
import subprocess

from ..core.environment import external_env


def browser(value):
    for token, label in (
        ("firefox", "Firefox"),
        ("brave", "Brave"),
        ("vivaldi", "Vivaldi"),
        ("edge", "Edge"),
        ("chromium", "Chromium"),
        ("chrome", "Chrome"),
    ):
        if token in value.lower():
            return label
    return ""


def read(*args):
    try:
        return subprocess.check_output(
            args,
            env=external_env(),
            timeout=0.8,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return ""


def youtube_windows(output):
    for line in output.splitlines():
        parts = line.split(None, 4)
        if len(parts) != 5:
            continue
        app = browser(parts[2])
        match = re.search(r" (?:-|—) (YouTube(?: Music)?)(?: (?:-|—) .*)?$", parts[4])
        if app and match:
            title = re.sub(r"^\(\d+\)\s*", "", parts[4][: match.start()])
            yield parts[0], app, f"{title} · {match[1]}"


def streams(output):
    try:
        data = json.loads(output)
    except ValueError:
        return
    if not isinstance(data, list):
        return
    for stream in data:
        if not isinstance(stream, dict) or stream.get("corked") not in (False, "no"):
            continue
        props = stream.get("properties") or {}
        if not isinstance(props, dict):
            continue
        app = browser(
            str(props.get("application.name")) + " " + str(props.get("application.process.binary"))
        )
        if app:
            title = str(props.get("media.name") or "")
            if title.lower() in ("", "playback", "audio stream", "audio", "chromium"):
                title = "Tarayıcı sesi"
            yield stream.get("index"), app, title


def browser_hints(services):
    known = {browser(service) for service in services}
    # Chrome normally advertises itself as chromium on the session bus.
    if "Chromium" in known:
        known.add("Chrome")
    windows = list(youtube_windows(read("wmctrl", "-lx")))
    for key, app, title in windows:
        if app not in known:
            yield ("window", key), title, app, "Pencere açık"
    for key, app, title in streams(read("pactl", "--format=json", "list", "sink-inputs")):
        if app in known:
            continue
        # A browser may play sound from another tab. Never infer playback from a window title.
        yield ("audio", key), title, app, "Ses etkin"
