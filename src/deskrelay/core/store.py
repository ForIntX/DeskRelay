"""Local state. Never import executable commands from an old session."""

import json
import sqlite3
from datetime import datetime
from pathlib import Path


def stamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


class Store:
    def __init__(self, directory: Path):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        legacy = directory / "devam.sqlite3"
        self.db = sqlite3.connect(legacy if legacy.is_file() else directory / "deskrelay.sqlite3")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS events(time TEXT, name TEXT, result TEXT);
        """)

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def save(self, **values):
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO state VALUES (?,?)",
                [(key, json.dumps(value)) for key, value in values.items()],
            )

    def recover(self):
        """Called once after acquiring the instance lock, before rotating sessions."""
        interrupted = self.get("monitoring")
        if self.get("running") and self.get("current"):
            self.save(recovered=self.get("current"))
        if interrupted:
            self.record(interrupted, "İzleme kesintiye uğradı")
        self.save(running=True)
        return interrupted

    def record(self, name, result):
        with self.db:
            self.db.execute("DELETE FROM state WHERE key='monitoring'")
            self.db.execute("INSERT INTO events VALUES (?,?,?)", (stamp(), name, result))
            self.db.execute(
                "DELETE FROM events WHERE rowid NOT IN (SELECT rowid FROM events ORDER BY rowid DESC LIMIT 50)"
            )

    def history(self):
        return self.db.execute("SELECT * FROM events ORDER BY rowid DESC").fetchall()

    def begin(self, session):
        if self.get("session") == session:
            return False
        previous = self.get("current")
        if previous is None:
            previous = self.get("previous")
        archive = self.get("archive", [])
        older = self.get("previous")
        if older and older.get("apps") and older != previous:
            archive = [older, *archive][:4]
        self.save(session=session, previous=previous, archive=archive, current=None, pinned=False)
        return True

    def capture(self, apps, pin=False):
        if not apps:
            return
        if pin or not self.get("pinned"):
            self.save(current={"apps": apps, "time": stamp()}, pinned=pin)

    def migrate(self, old, settings, *, legacy_session=None, session=None):
        if self.get("migrated"):
            return
        data = json.loads(old.read_text(encoding="utf-8")) if old.is_file() else {}
        prefs = json.loads(settings.read_text(encoding="utf-8")) if settings.is_file() else {}
        values = {k: data[k] for k in ("done", "next", "restore", "tray", "excluded") if k in data}
        if data:
            values.setdefault("restore", True)

        def convert(snap):
            if not snap:
                return None
            return {
                "time": snap.get("time", ""),
                "apps": [
                    {
                        "id": i,
                        "name": i.removesuffix(".desktop"),
                        "folders": snap.get("folders", {}).get(i, []),
                    }
                    for i in snap.get("ids", [])
                    if Path(i).name == i and i.endswith(".desktop")
                ],
            }

        if legacy_session and session and data.get("session") == legacy_session:
            values.update(
                session=session,
                current=convert(data.get("current")),
                previous=convert(data.get("previous")),
                pinned=bool(data.get("pinned")),
            )
        else:
            values["previous"] = convert(data.get("current") or data.get("previous"))
        with self.db:
            self.db.executemany(
                "INSERT INTO events VALUES (?,?,?)", reversed(data.get("history", [])[:50])
            )
            self.save(**values, delay=prefs.get("delay_seconds", 120), migrated=True)
