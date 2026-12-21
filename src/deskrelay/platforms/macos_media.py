"""QuickTime media discovery. Only query an already running player."""

import json
import subprocess
from collections import Counter

from ..i18n import tr
from ..services.native_media import NativePlayer, sample

SCRIPT = r"""
function run() {
    const qt = Application("com.apple.QuickTimePlayerX");
    if (!qt.running()) return "[]";
    const rows = [];
    for (const doc of qt.documents()) {
        try {
            const file = doc.file();
            if (!file) continue;
            rows.push({file: file.toString(), title: doc.name(),
                       position: doc.currentTime(), duration: doc.duration(),
                       playing: doc.playing(), repeat: doc.looping()});
        } catch (err) {
            // An unsaved recording or a document that disappeared mid-scan.
            if (err.errorNumber === -1743) throw err;
        }
    }
    return JSON.stringify(rows);
}
"""


def parse(rows):
    movies = []
    counts = Counter(row.get("file") for row in rows)
    for row in rows:
        path = row.get("file")
        if (
            not path
            or counts[path] != 1
            or not isinstance(row.get("playing"), bool)
            or not isinstance(row.get("repeat"), bool)
        ):
            continue
        try:
            playback = sample(
                "Playing" if row["playing"] else "Paused",
                (path,),
                row["title"],
                row["position"],
                row["duration"],
                1.0,
                row["repeat"],
            )
        except (TypeError, KeyError, ValueError):
            continue
        movies.append((NativePlayer("quicktime", path, "QuickTime Player"), playback))
    return movies


def sessions():
    result = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", SCRIPT],
        capture_output=True,
        text=True,
        timeout=8,
    )
    if result.returncode:
        raise RuntimeError(tr("QuickTime okunamadı. Otomasyon iznini kontrol et."))
    return parse(json.loads(result.stdout))
