"""Read a snapshot without accessing any GUI object from a worker thread."""

import sys
from dataclasses import dataclass
from pathlib import Path

from ..diagnostics import failure
from ..core.jobs import read_codex_entries, read_process_entries
from .downloads import partial_downloads
from ..platforms.linux_media import browser_hints
from .media import read_media_entries
from .native_media import entries as native_entries


SOURCE_NAMES = {
    "download": "İndirme",
    "process": "İşlem",
    "codex": "Codex",
    "media": "Medya",
    "command": "Komut",
}


@dataclass(frozen=True)
class Entry:
    key: tuple
    name: str
    detail: str
    status: str
    args: tuple | None
    tooltip: str = ""
    source: str = "process"

    @property
    def identity(self):
        return self.source, self.key


def discover(source, *, quicktime=False):
    rows = []
    if source == "all":
        # An unavailable player or log must not hide other running jobs.
        kinds = ["codex", "process"]
        if sys.platform in ("linux", "win32") or (sys.platform == "darwin" and quicktime):
            kinds.insert(1, "media")
        for kind in kinds:
            try:
                rows.extend(
                    item
                    for item in discover(kind, quicktime=quicktime)
                    if item.args is not None or kind == "media"
                )
            except Exception as error:
                failure("source discovery", error)
                rows.append(
                    Entry((), SOURCE_NAMES[kind], "", "Erişilemiyor", None, str(error), kind)
                )
        downloads = [
            Entry(
                (name,),
                name,
                size,
                "Kısmi dosya",
                None,
                "Geçici indirme dosyası. Duraklatılmış veya iptal edilmiş olabilir. Yalnızca bilgi amaçlıdır.",
                "download",
            )
            for name, size in partial_downloads()
        ]
        return downloads + sorted(rows, key=lambda row: row.args is None)
    if source == "codex":
        labels = {
            "task_started": "Çalışıyor",
            "task_complete": "Tamamlandı",
            "turn_aborted": "Durduruldu",
        }
        for path, project, date, (event, turn) in read_codex_entries():
            key = (str(path), turn)
            rows.append(
                Entry(
                    key,
                    Path(project).name or project,
                    date,
                    labels[event],
                    key if event == "task_started" else None,
                    project,
                    source="codex",
                )
            )
        rows.sort(key=lambda row: row.args is None)
    elif source == "process":
        for pid, name, started, label in read_process_entries():
            key = (pid, started)
            title = f"{label} · {name}" if label else name
            rows.append(Entry(key, title, str(pid), "Çalışıyor", key))
    elif source == "media":
        if sys.platform == "win32":
            entries = native_entries("windows")
        elif sys.platform == "darwin":
            entries = native_entries("quicktime") if quicktime else []
        else:
            try:
                entries = read_media_entries()
            except (RuntimeError, OSError, KeyError) as error:
                entries = []
                rows.append(
                    Entry(
                        (), "Medya oturumları", "MPRIS", "Erişilemiyor", None, str(error), "media"
                    )
                )
        for player, sample in entries:
            key = (player.owner, sample.track, sample.duration)
            rows.append(
                Entry(
                    key,
                    sample.title or player.service,
                    player.label if hasattr(player, "label") else player.service.split(".")[3],
                    "Erişilemiyor"
                    if sample.reason
                    else "Oynatılıyor"
                    if sample.status == "Playing"
                    else "Duraklatıldı",
                    (player, sample) if sample.can_watch else None,
                    ""
                    if sample.can_watch
                    else sample.reason
                    or (
                        "Tekrar modu açık."
                        if sample.repeat
                        else "Oynatıcı parça kimliği, süre veya konum bilgisini eksiksiz bildirmiyor."
                    ),
                    source="media",
                )
            )
        if sys.platform == "linux":
            for key, title, browser, status in browser_hints(p.service for p, _ in entries):
                rows.append(
                    Entry(
                        key,
                        title,
                        browser,
                        status,
                        None,
                        "Tarayıcı bitiş bilgisini paylaşmıyor. Bu satır yalnızca bilgi amaçlıdır.",
                        "media",
                    )
                )
    return rows
