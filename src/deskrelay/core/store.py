"""Local state. Never import executable commands from an old session."""

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .autonomy import DEFAULT_AUTONOMY_SETTINGS, redact_text

SCHEMA_VERSION = 2


def stamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _redact_value(value):
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _redact_value(v) for k, v in value.items()}
    return value


class Store:
    def __init__(self, directory: Path):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        legacy = directory / "devam.sqlite3"
        self.path = legacy if legacy.is_file() else directory / "deskrelay.sqlite3"
        self.directory = directory
        self.db = sqlite3.connect(self.path, timeout=5.0)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=5000")
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
        except sqlite3.Error:
            pass
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS events(time TEXT, name TEXT, result TEXT);
        CREATE TABLE IF NOT EXISTS handoffs(
            id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL,
            saved TEXT NOT NULL, payload TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS handoff_project ON handoffs(project, id);
        """)
        self._migrate_schema()

    def _migrate_schema(self):
        version = self.get("schema_version", 1)
        if version >= SCHEMA_VERSION:
            return
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS checkpoints(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_key TEXT NOT NULL,
            project_path TEXT NOT NULL,
            project_name TEXT NOT NULL DEFAULT '',
            agent_name TEXT NOT NULL DEFAULT '',
            session_id TEXT NOT NULL DEFAULT '',
            latest_revision_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS checkpoints_project ON checkpoints(project_key, id);

        CREATE TABLE IF NOT EXISTS checkpoint_revisions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            checkpoint_id INTEGER NOT NULL REFERENCES checkpoints(id) ON DELETE CASCADE,
            revision_no INTEGER NOT NULL,
            legacy_handoff_id INTEGER,
            objective TEXT NOT NULL DEFAULT '',
            completed_tasks_json TEXT NOT NULL DEFAULT '[]',
            remaining_tasks_json TEXT NOT NULL DEFAULT '[]',
            execution_state TEXT NOT NULL DEFAULT 'in_progress',
            decisions TEXT NOT NULL DEFAULT '',
            known_problems TEXT NOT NULL DEFAULT '',
            failed_attempts TEXT NOT NULL DEFAULT '',
            test_results TEXT NOT NULL DEFAULT '',
            modified_files_json TEXT NOT NULL DEFAULT '[]',
            dependencies_json TEXT NOT NULL DEFAULT '[]',
            next_action TEXT NOT NULL DEFAULT '',
            issues TEXT NOT NULL DEFAULT '',
            raw_done TEXT NOT NULL DEFAULT '',
            raw_current TEXT NOT NULL DEFAULT '',
            digest TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS revisions_checkpoint ON checkpoint_revisions(checkpoint_id, revision_no);
        CREATE UNIQUE INDEX IF NOT EXISTS revisions_legacy ON checkpoint_revisions(legacy_handoff_id)
            WHERE legacy_handoff_id IS NOT NULL;

        CREATE TABLE IF NOT EXISTS continuation_proposals(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            checkpoint_id INTEGER REFERENCES checkpoints(id) ON DELETE SET NULL,
            revision_id INTEGER REFERENCES checkpoint_revisions(id) ON DELETE SET NULL,
            revision_digest TEXT NOT NULL DEFAULT '',
            agent_name TEXT NOT NULL,
            session_id TEXT NOT NULL,
            executable TEXT NOT NULL,
            argv_json TEXT NOT NULL,
            project_path TEXT NOT NULL,
            working_dir TEXT NOT NULL,
            prompt TEXT NOT NULL DEFAULT '',
            required_env_json TEXT NOT NULL DEFAULT '[]',
            required_files_json TEXT NOT NULL DEFAULT '[]',
            requires_desktop INTEGER NOT NULL DEFAULT 0,
            requires_network INTEGER NOT NULL DEFAULT 0,
            auth_check_argv_json TEXT,
            expected_completion TEXT NOT NULL DEFAULT '',
            progress_summary TEXT NOT NULL DEFAULT '',
            remaining_tasks_json TEXT NOT NULL DEFAULT '[]',
            timeout_sec INTEGER NOT NULL DEFAULT 3600,
            status TEXT NOT NULL DEFAULT 'proposed',
            grant_id INTEGER,
            approval_digest TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            revoked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS proposals_checkpoint ON continuation_proposals(checkpoint_id, status);

        CREATE TABLE IF NOT EXISTS continuation_runs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            proposal_id INTEGER REFERENCES continuation_proposals(id) ON DELETE SET NULL,
            workflow_id INTEGER,
            workflow_step_id INTEGER,
            execution_mode TEXT NOT NULL,
            state TEXT NOT NULL,
            state_reason TEXT NOT NULL DEFAULT '',
            approval_digest TEXT NOT NULL,
            approved_at TEXT,
            approved_by TEXT NOT NULL DEFAULT '',
            boot_id_before TEXT,
            power_action TEXT NOT NULL DEFAULT '',
            requested_at REAL NOT NULL,
            expires_at REAL,
            claimed_at REAL,
            started_at REAL,
            finished_at REAL,
            pid INTEGER,
            pid_create_time REAL,
            exit_code INTEGER,
            retry_count INTEGER NOT NULL DEFAULT 0,
            max_retries INTEGER NOT NULL DEFAULT 2,
            restart_count INTEGER NOT NULL DEFAULT 0,
            max_restarts INTEGER NOT NULL DEFAULT 2,
            timeout_sec INTEGER NOT NULL DEFAULT 3600,
            result_summary TEXT NOT NULL DEFAULT '',
            report_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS runs_state ON continuation_runs(state, requested_at);

        CREATE TABLE IF NOT EXISTS agent_grants(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_name TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            permission_level TEXT NOT NULL,
            project_paths_json TEXT NOT NULL DEFAULT '[]',
            allowed_executables_json TEXT NOT NULL DEFAULT '[]',
            workflow_id INTEGER,
            one_time INTEGER NOT NULL DEFAULT 0,
            max_executions INTEGER NOT NULL DEFAULT 10,
            executions_used INTEGER NOT NULL DEFAULT 0,
            max_restarts INTEGER NOT NULL DEFAULT 1,
            restarts_used INTEGER NOT NULL DEFAULT 0,
            max_runtime_sec INTEGER NOT NULL DEFAULT 3600,
            allow_power_actions_json TEXT NOT NULL DEFAULT '[]',
            expires_at REAL,
            revoked_at TEXT,
            created_at TEXT NOT NULL,
            last_used_at TEXT
        );

        CREATE TABLE IF NOT EXISTS workflows(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            project_path TEXT NOT NULL,
            status TEXT NOT NULL,
            execution_mode TEXT NOT NULL,
            grant_id INTEGER,
            max_restarts INTEGER NOT NULL DEFAULT 2,
            restarts_used INTEGER NOT NULL DEFAULT 0,
            max_retries INTEGER NOT NULL DEFAULT 2,
            timeout_sec INTEGER NOT NULL DEFAULT 7200,
            definition_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at REAL,
            finished_at REAL,
            paused_at REAL,
            expires_at REAL,
            report_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS workflows_status ON workflows(status, updated_at);

        CREATE TABLE IF NOT EXISTS workflow_steps(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workflow_id INTEGER NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
            step_key TEXT NOT NULL,
            title TEXT NOT NULL,
            step_type TEXT NOT NULL,
            depends_on_json TEXT NOT NULL DEFAULT '[]',
            condition_json TEXT NOT NULL DEFAULT '{}',
            payload_json TEXT NOT NULL DEFAULT '{}',
            state TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            max_retries INTEGER NOT NULL DEFAULT 0,
            timeout_sec INTEGER NOT NULL DEFAULT 1800,
            exit_code INTEGER,
            started_at REAL,
            finished_at REAL,
            error_summary TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS steps_workflow ON workflow_steps(workflow_id, step_key);

        CREATE TABLE IF NOT EXISTS audit_log(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            actor TEXT NOT NULL,
            event_type TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS audit_time ON audit_log(id);
        """)
        self._backfill_handoffs()
        defaults = {
            k: v for k, v in DEFAULT_AUTONOMY_SETTINGS.items() if self.get(k) is None
        }
        self.save(**defaults, schema_version=SCHEMA_VERSION)

    def _backfill_handoffs(self):
        rows = self.db.execute(
            "SELECT id, project, saved, payload FROM handoffs ORDER BY id ASC"
        ).fetchall()
        with self.db:
            for handoff_id, project_key, saved, payload in rows:
                exists = self.db.execute(
                    "SELECT 1 FROM checkpoint_revisions WHERE legacy_handoff_id=?",
                    (handoff_id,),
                ).fetchone()
                if exists:
                    continue
                try:
                    data = json.loads(payload)
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue
                project_path = str(data.get("project") or project_key)
                norm_key = os.path.normcase(project_path)
                agent_name = str(data.get("agent") or "").strip()
                session_id = str(data.get("reference") or "").strip()
                project_name = str(data.get("name") or Path(project_path).name).strip()
                cp_row = self.db.execute(
                    """SELECT id FROM checkpoints
                       WHERE project_key=? AND agent_name=? AND session_id=?
                       ORDER BY id DESC LIMIT 1""",
                    (norm_key, agent_name, session_id),
                ).fetchone()
                if cp_row:
                    cp_id = cp_row[0]
                    rev_no = (
                        self.db.execute(
                            "SELECT COALESCE(MAX(revision_no), 0) FROM checkpoint_revisions WHERE checkpoint_id=?",
                            (cp_id,),
                        ).fetchone()[0]
                        + 1
                    )
                else:
                    cur = self.db.execute(
                        """INSERT INTO checkpoints(
                            project_key, project_path, project_name, agent_name, session_id,
                            created_at, updated_at
                        ) VALUES (?,?,?,?,?,?,?)""",
                        (norm_key, project_path, project_name, agent_name, session_id, saved, saved),
                    )
                    cp_id = cur.lastrowid
                    rev_no = 1
                resume_argv = data.get("resume_argv")
                clean_data = {k: v for k, v in data.items() if k != "resume_argv"}
                digest = hashlib.sha256(
                    json.dumps(clean_data, ensure_ascii=False, sort_keys=True).encode("utf-8")
                ).hexdigest()
                rev_cur = self.db.execute(
                    """INSERT INTO checkpoint_revisions(
                        checkpoint_id, revision_no, legacy_handoff_id, objective,
                        execution_state, next_action, issues, raw_done, raw_current,
                        digest, created_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        cp_id,
                        rev_no,
                        handoff_id,
                        str(clean_data.get("current") or ""),
                        "in_progress",
                        str(clean_data.get("next") or ""),
                        str(clean_data.get("issues") or ""),
                        str(clean_data.get("done") or ""),
                        str(clean_data.get("current") or ""),
                        digest,
                        saved,
                    ),
                )
                rev_id = rev_cur.lastrowid
                self.db.execute(
                    "UPDATE checkpoints SET latest_revision_id=?, updated_at=? WHERE id=?",
                    (rev_id, saved, cp_id),
                )
                if (
                    isinstance(resume_argv, list)
                    and resume_argv
                    and all(isinstance(a, str) for a in resume_argv)
                ):
                    self.db.execute(
                        """INSERT INTO continuation_proposals(
                            checkpoint_id, revision_id, revision_digest, agent_name, session_id,
                            executable, argv_json, project_path, working_dir, prompt,
                            status, created_at, updated_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            cp_id,
                            rev_id,
                            digest,
                            agent_name or "unknown",
                            session_id or f"legacy-{handoff_id}",
                            resume_argv[0],
                            json.dumps(resume_argv, ensure_ascii=False),
                            project_path,
                            project_path,
                            "",
                            "proposed",
                            saved,
                            saved,
                        ),
                    )

    @contextmanager
    def transaction(self):
        """Run an atomic BEGIN IMMEDIATE transaction safe across local processes."""
        in_tx = self.db.in_transaction
        if not in_tx:
            self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
            if not in_tx:
                self.db.commit()
        except Exception:
            if not in_tx and self.db.in_transaction:
                self.db.rollback()
            raise

    def check_integrity(self):
        try:
            row = self.db.execute("PRAGMA quick_check").fetchone()
            ok = bool(row and row[0] == "ok")
            return ok, str(row[0] if row else "empty")
        except sqlite3.Error as error:
            return False, type(error).__name__

    def audit(self, actor, event_type, target_type, target_id="", status="ok", details=None):
        safe_details = _redact_value(details or {})
        with self.db:
            self.db.execute(
                """INSERT INTO audit_log(
                    timestamp, actor, event_type, target_type, target_id, status, details_json
                ) VALUES (?,?,?,?,?,?,?)""",
                (
                    stamp(),
                    str(actor)[:120],
                    str(event_type)[:120],
                    str(target_type)[:80],
                    str(target_id)[:120],
                    str(status)[:40],
                    json.dumps(safe_details, ensure_ascii=False),
                ),
            )
            self.db.execute(
                "DELETE FROM audit_log WHERE id NOT IN (SELECT id FROM audit_log ORDER BY id DESC LIMIT 1000)"
            )

    def audit_entries(self, limit=100):
        rows = self.db.execute(
            """SELECT id, timestamp, actor, event_type, target_type, target_id, status, details_json
               FROM audit_log ORDER BY id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        result = []
        for row in rows:
            try:
                details = json.loads(row[7])
            except ValueError:
                details = {}
            result.append(
                {
                    "id": row[0],
                    "timestamp": row[1],
                    "actor": row[2],
                    "event_type": row[3],
                    "target_type": row[4],
                    "target_id": row[5],
                    "status": row[6],
                    "details": details,
                }
            )
        return result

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
        self.save(running=True, restart_inbox=None)
        return interrupted

    def record(self, name, result, *, finish_monitor=True):
        with self.db:
            if finish_monitor:
                self.db.execute("DELETE FROM state WHERE key IN ('monitoring', 'restart_inbox')")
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
