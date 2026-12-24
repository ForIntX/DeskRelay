"""Local project handoffs. Notes are untrusted text, never executable instructions."""

import hashlib
import json
import os
import sys
from pathlib import Path

from .store import stamp

FLAGS = ("--save-context", "--read-context", "--verify-context")
FIELDS = ("name", "agent", "reference", "done", "current", "next", "issues")
MAX_BYTES = 65536


def normalize(data):
    if not isinstance(data, dict) or set(data) - {"project", *FIELDS}:
        raise ValueError("unexpected context fields")
    if not all(isinstance(data.get(key, ""), str) for key in ("project", *FIELDS)):
        raise ValueError("expected text")
    if not all(data.get(key, "").strip() for key in ("project", "current", "next")):
        raise ValueError("missing project, current or next")
    values = {key: data.get(key, "").strip() for key in FIELDS}
    for key in ("name", "agent", "reference"):
        if len(values[key]) > 180 or (values[key] and not values[key].isprintable()):
            raise ValueError("invalid context label")
    values["project"] = data["project"]
    if any("\0" in v for v in values.values()) or len(encode(values)) > MAX_BYTES:
        raise ValueError("invalid or oversized handoff")
    return values


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")


def fingerprint(record):
    return hashlib.sha256(encode(record)).hexdigest()


def decode_record(row):
    key, saved, payload = row
    data = json.loads(payload)
    # Only an explicit CLI option can add a proposal. Notes never supply commands.
    argv = data.pop("resume_argv", None) if isinstance(data, dict) else None
    record = dict(normalize(data), id=key, saved=saved)
    if argv is not None:
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise ValueError("invalid resume proposal")
        record["resume_argv"] = argv
    return record


def save(store, data, *, resume_argv=None):
    values = normalize(data)
    folder = Path(values["project"]).expanduser().resolve(strict=True)
    if not folder.is_dir():
        raise ValueError("project must be a directory")
    values["project"] = str(folder)
    values = normalize(values)
    if resume_argv is not None:
        from ..services.restart import command

        if not values["agent"]:
            raise ValueError("missing agent")
        values["resume_argv"] = command(resume_argv, folder)["argv"]
        key = os.getenv("DESKRELAY_RUN_KEY")
        if key and key in encode(values).decode("utf-8"):
            raise ValueError("grant in checkpoint")
    payload = encode(values).decode("utf-8")
    if len(payload.encode("utf-8")) > MAX_BYTES:
        raise ValueError("oversized checkpoint")
    now = stamp()
    with store.db:
        result = store.db.execute(
            "INSERT INTO handoffs(project, saved, payload) VALUES(?,?,?)",
            (os.path.normcase(str(folder)), now, payload),
        )
        handoff_id = result.lastrowid
        _sync_handoff_to_v2(store, handoff_id, values, now)
    return handoff_id


def records(store, project=None, *, limit=100, offset=0):
    query = "SELECT id, saved, payload FROM handoffs"
    args = []
    if project is not None:
        query += " WHERE project=?"
        args.append(os.path.normcase(str(Path(project).expanduser().resolve())))
    rows = store.db.execute(query + " ORDER BY id DESC LIMIT ? OFFSET ?", (*args, limit, offset))
    return [decode_record(row) for row in rows]


def delete(store, key):
    with store.db:
        store.db.execute("DELETE FROM handoffs WHERE id=?", (key,))


def current_record(store, key, digest):
    """Re-read the latest version for this folder. A newer save invalidates queued checks."""
    row = store.db.execute(
        """SELECT id, saved, payload FROM handoffs WHERE id=(
           SELECT MAX(id) FROM handoffs WHERE project=(SELECT project FROM handoffs WHERE id=?)
        )""",
        (key,),
    ).fetchone()
    if not row or row[0] != key:
        return None
    data = decode_record(row)
    if Path(data["project"]).is_dir() and fingerprint(data) == digest:
        return data
    return None


def verify(store, key, digest):
    return current_record(store, key, digest) is not None


def cli(store, args):
    flag, *params = args
    if flag == "--verify-context" and len(params) == 2:
        return 0 if verify(store, int(params[0]), params[1]) else 2
    if flag == "--save-context" and params:
        if len(params) != 1 and (len(params) < 3 or params[1] != "--resume-with"):
            return 2
        path = params[0]
        if path == "-" and sys.stdin is not None:
            raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        elif path != "-" and Path(path).is_file():
            with open(path, "rb") as source:
                raw = source.read(MAX_BYTES + 1)
        else:
            return 2
        if len(raw) > MAX_BYTES:
            return 2
        key = save(store, json.loads(raw.decode("utf-8-sig")), resume_argv=params[2:] or None)
        if sys.stdout is not None:
            print(key)
        return 0
    if flag == "--read-context" and len(params) in (1, 2):
        latest = records(store, params[0], limit=1)
        if not latest:
            return 2
        content = encode(latest[0]) + b"\n"
        if len(params) == 2:
            # Never replace a user's file. Restrict exports on systems with POSIX modes.
            fd = os.open(params[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as dest:
                dest.write(content)
        elif sys.stdout is not None:
            sys.stdout.buffer.write(content)
        else:
            return 2
        return 0
    return 2


class ContextCheck:
    """Revalidate on every timer tick, including the final one before dispatch."""

    def __init__(self, store, key, digest):
        self.store = store
        self.key = key
        self.digest = digest

    def poll(self):
        from ..i18n import tr

        if not verify(self.store, self.key, self.digest):
            raise RuntimeError(tr("AI kaydı değişti veya okunamadı. Bitiş eylemi iptal edildi."))
        return self.key


# ---------------------------------------------------------------------------
# V2 structured checkpoints, revision history & separate continuation proposals
# ---------------------------------------------------------------------------

FORBIDDEN_TEXT_COMMAND_KEYS = {
    "resume_argv",
    "command",
    "commands",
    "argv",
    "continuation_command",
    "exec",
    "shell",
    "script",
    "proposal",
}

V2_TEXT_FIELDS = (
    "objective",
    "execution_state",
    "decisions",
    "known_problems",
    "failed_attempts",
    "test_results",
    "next_action",
    "issues",
    "done",
    "current",
)

V2_LIST_FIELDS = (
    "completed_tasks",
    "remaining_tasks",
    "modified_files",
    "dependencies",
)

EXECUTION_STATES = {
    "in_progress",
    "paused",
    "blocked",
    "waiting_for_approval",
    "waiting_for_restart",
    "completed",
    "failed",
}


def _to_str_list(value, field_name):
    if value is None:
        return []
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    if isinstance(value, list) and all(isinstance(item, str) and "\0" not in item for item in value):
        return [item.strip() for item in value if item.strip()]
    raise ValueError(f"{field_name} must be a list of strings")


def _sync_handoff_to_v2(store, handoff_id, values, saved):
    """Mirror a legacy handoff save into normalized v2 checkpoint tables."""
    project_path = str(values["project"])
    norm_key = os.path.normcase(project_path)
    agent_name = str(values.get("agent") or "").strip()
    session_id = str(values.get("reference") or "").strip()
    project_name = str(values.get("name") or Path(project_path).name).strip()
    cp_row = store.db.execute(
        """SELECT id FROM checkpoints
           WHERE project_key=? AND agent_name=? AND session_id=?
           ORDER BY id DESC LIMIT 1""",
        (norm_key, agent_name, session_id),
    ).fetchone()
    if cp_row:
        cp_id = cp_row[0]
        rev_no = (
            store.db.execute(
                "SELECT COALESCE(MAX(revision_no), 0) FROM checkpoint_revisions WHERE checkpoint_id=?",
                (cp_id,),
            ).fetchone()[0]
            + 1
        )
    else:
        cur = store.db.execute(
            """INSERT INTO checkpoints(
                project_key, project_path, project_name, agent_name, session_id,
                created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?)""",
            (norm_key, project_path, project_name, agent_name, session_id, saved, saved),
        )
        cp_id = cur.lastrowid
        rev_no = 1
    clean = {k: v for k, v in values.items() if k != "resume_argv"}
    digest = hashlib.sha256(encode(clean)).hexdigest()
    rev_cur = store.db.execute(
        """INSERT INTO checkpoint_revisions(
            checkpoint_id, revision_no, legacy_handoff_id, objective,
            execution_state, next_action, issues, raw_done, raw_current,
            digest, created_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            cp_id,
            rev_no,
            handoff_id,
            clean.get("current", ""),
            "in_progress",
            clean.get("next", ""),
            clean.get("issues", ""),
            clean.get("done", ""),
            clean.get("current", ""),
            digest,
            saved,
        ),
    )
    rev_id = rev_cur.lastrowid
    store.db.execute(
        "UPDATE checkpoints SET project_name=?, latest_revision_id=?, updated_at=? WHERE id=?",
        (project_name, rev_id, saved, cp_id),
    )
    resume_argv = values.get("resume_argv")
    if resume_argv:
        store.db.execute(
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
                session_id or f"handoff-{handoff_id}",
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


def _revision_digest(rev_dict):
    return hashlib.sha256(encode(rev_dict)).hexdigest()


def save_v2(store, data, *, checkpoint_id=None):
    """Save a structured v2 checkpoint revision. Text fields can never carry executable commands."""
    if not isinstance(data, dict):
        raise ValueError("checkpoint data must be a dictionary")
    forbidden = set(data) & FORBIDDEN_TEXT_COMMAND_KEYS
    if forbidden:
        raise ValueError(f"Executable fields forbidden in checkpoint text: {sorted(forbidden)}")

    project_raw = str(data.get("project_path") or data.get("project") or "").strip()
    if not project_raw:
        raise ValueError("project path is required")
    folder = Path(project_raw).expanduser().resolve(strict=True)
    if not folder.is_dir():
        raise ValueError("project must be a directory")
    project_path = str(folder)
    norm_key = os.path.normcase(project_path)

    project_name = str(data.get("project_name") or data.get("name") or folder.name).strip()
    agent_name = str(data.get("agent_name") or data.get("agent") or "").strip()
    session_id = str(data.get("session_id") or data.get("reference") or "").strip()
    for lbl_name, lbl_val in (
        ("project_name", project_name),
        ("agent_name", agent_name),
        ("session_id", session_id),
    ):
        if len(lbl_val) > 180 or (lbl_val and not lbl_val.isprintable()):
            raise ValueError(f"invalid {lbl_name}")

    objective = str(data.get("objective") or data.get("current") or "").strip()
    next_action = str(data.get("next_action") or data.get("next") or "").strip()
    if not objective or not next_action:
        raise ValueError("missing objective/current or next_action/next")

    exec_state = str(data.get("execution_state") or "in_progress").strip().lower()
    if exec_state not in EXECUTION_STATES:
        raise ValueError(f"invalid execution_state: {exec_state}")

    rev_data = {
        "objective": objective,
        "execution_state": exec_state,
        "decisions": str(data.get("decisions") or "").strip(),
        "known_problems": str(data.get("known_problems") or "").strip(),
        "failed_attempts": str(data.get("failed_attempts") or "").strip(),
        "test_results": str(data.get("test_results") or "").strip(),
        "next_action": next_action,
        "issues": str(data.get("issues") or "").strip(),
        "raw_done": str(data.get("done") or "").strip(),
        "raw_current": str(data.get("current") or objective).strip(),
        "completed_tasks": _to_str_list(data.get("completed_tasks"), "completed_tasks"),
        "remaining_tasks": _to_str_list(data.get("remaining_tasks"), "remaining_tasks"),
        "modified_files": _to_str_list(data.get("modified_files"), "modified_files"),
        "dependencies": _to_str_list(data.get("dependencies"), "dependencies"),
    }
    if any("\0" in v for v in rev_data.values() if isinstance(v, str)):
        raise ValueError("null byte in checkpoint text")
    if len(encode(rev_data)) > MAX_BYTES * 2:
        raise ValueError("oversized checkpoint")

    digest = _revision_digest(rev_data)
    now = stamp()

    with store.transaction():
        if checkpoint_id is not None:
            row = store.db.execute(
                "SELECT id FROM checkpoints WHERE id=?", (int(checkpoint_id),)
            ).fetchone()
            if not row:
                raise ValueError(f"checkpoint {checkpoint_id} not found")
            cp_id = row[0]
        else:
            cp_row = store.db.execute(
                """SELECT id FROM checkpoints
                   WHERE project_key=? AND agent_name=? AND session_id=?
                   ORDER BY id DESC LIMIT 1""",
                (norm_key, agent_name, session_id),
            ).fetchone()
            if cp_row:
                cp_id = cp_row[0]
            else:
                cur = store.db.execute(
                    """INSERT INTO checkpoints(
                        project_key, project_path, project_name, agent_name, session_id,
                        created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?)""",
                    (norm_key, project_path, project_name, agent_name, session_id, now, now),
                )
                cp_id = cur.lastrowid

        rev_no = (
            store.db.execute(
                "SELECT COALESCE(MAX(revision_no), 0) FROM checkpoint_revisions WHERE checkpoint_id=?",
                (cp_id,),
            ).fetchone()[0]
            + 1
        )
        rev_cur = store.db.execute(
            """INSERT INTO checkpoint_revisions(
                checkpoint_id, revision_no, objective, completed_tasks_json, remaining_tasks_json,
                execution_state, decisions, known_problems, failed_attempts, test_results,
                modified_files_json, dependencies_json, next_action, issues, raw_done, raw_current,
                digest, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                cp_id,
                rev_no,
                rev_data["objective"],
                json.dumps(rev_data["completed_tasks"], ensure_ascii=False),
                json.dumps(rev_data["remaining_tasks"], ensure_ascii=False),
                rev_data["execution_state"],
                rev_data["decisions"],
                rev_data["known_problems"],
                rev_data["failed_attempts"],
                rev_data["test_results"],
                json.dumps(rev_data["modified_files"], ensure_ascii=False),
                json.dumps(rev_data["dependencies"], ensure_ascii=False),
                rev_data["next_action"],
                rev_data["issues"],
                rev_data["raw_done"],
                rev_data["raw_current"],
                digest,
                now,
            ),
        )
        rev_id = rev_cur.lastrowid
        store.db.execute(
            """UPDATE checkpoints SET project_name=?, agent_name=?, session_id=?,
               latest_revision_id=?, updated_at=? WHERE id=?""",
            (project_name, agent_name, session_id, rev_id, now, cp_id),
        )
    return {"checkpoint_id": cp_id, "revision_id": rev_id, "revision_no": rev_no, "digest": digest}


def _row_to_revision(row):
    return {
        "id": row[0],
        "checkpoint_id": row[1],
        "revision_no": row[2],
        "legacy_handoff_id": row[3],
        "objective": row[4],
        "completed_tasks": json.loads(row[5]),
        "remaining_tasks": json.loads(row[6]),
        "execution_state": row[7],
        "decisions": row[8],
        "known_problems": row[9],
        "failed_attempts": row[10],
        "test_results": row[11],
        "modified_files": json.loads(row[12]),
        "dependencies": json.loads(row[13]),
        "next_action": row[14],
        "issues": row[15],
        "done": row[16],
        "current": row[17],
        "digest": row[18],
        "created_at": row[19],
    }


_REVISION_COLS = """
    id, checkpoint_id, revision_no, legacy_handoff_id, objective,
    completed_tasks_json, remaining_tasks_json, execution_state,
    decisions, known_problems, failed_attempts, test_results,
    modified_files_json, dependencies_json, next_action, issues,
    raw_done, raw_current, digest, created_at
"""


def get_checkpoint(store, checkpoint_id):
    row = store.db.execute(
        """SELECT id, project_path, project_name, agent_name, session_id,
                  latest_revision_id, created_at, updated_at
           FROM checkpoints WHERE id=?""",
        (int(checkpoint_id),),
    ).fetchone()
    if not row:
        return None
    latest_rev = None
    if row[5]:
        rev_row = store.db.execute(
            f"SELECT {_REVISION_COLS} FROM checkpoint_revisions WHERE id=?",
            (row[5],),
        ).fetchone()
        if rev_row:
            latest_rev = _row_to_revision(rev_row)
    return {
        "id": row[0],
        "project_path": row[1],
        "project_name": row[2],
        "agent_name": row[3],
        "session_id": row[4],
        "latest_revision_id": row[5],
        "created_at": row[6],
        "updated_at": row[7],
        "latest_revision": latest_rev,
    }


def list_checkpoints(store, project=None, *, limit=100):
    query = """SELECT id, project_path, project_name, agent_name, session_id,
                      latest_revision_id, created_at, updated_at
               FROM checkpoints"""
    args = []
    if project is not None:
        query += " WHERE project_key=?"
        args.append(os.path.normcase(str(Path(project).expanduser().resolve())))
    query += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    results = []
    for row in store.db.execute(query, args).fetchall():
        cp = get_checkpoint(store, row[0])
        if cp:
            results.append(cp)
    return results


def list_revisions(store, checkpoint_id):
    rows = store.db.execute(
        f"SELECT {_REVISION_COLS} FROM checkpoint_revisions WHERE checkpoint_id=? ORDER BY revision_no DESC",
        (int(checkpoint_id),),
    ).fetchall()
    return [_row_to_revision(row) for row in rows]


def restore_revision(store, checkpoint_id, revision_id):
    """Create a new head revision from an older revision's data ONLY (never revives commands)."""
    cp = get_checkpoint(store, checkpoint_id)
    if not cp:
        raise ValueError("checkpoint not found")
    row = store.db.execute(
        f"SELECT {_REVISION_COLS} FROM checkpoint_revisions WHERE id=? AND checkpoint_id=?",
        (int(revision_id), int(checkpoint_id)),
    ).fetchone()
    if not row:
        raise ValueError("revision not found")
    rev = _row_to_revision(row)
    return save_v2(
        store,
        {
            "project_path": cp["project_path"],
            "project_name": cp["project_name"],
            "agent_name": cp["agent_name"],
            "session_id": cp["session_id"],
            "objective": rev["objective"],
            "execution_state": rev["execution_state"],
            "decisions": rev["decisions"],
            "known_problems": rev["known_problems"],
            "failed_attempts": rev["failed_attempts"],
            "test_results": rev["test_results"],
            "next_action": rev["next_action"],
            "issues": rev["issues"],
            "done": rev["done"],
            "current": rev["current"],
            "completed_tasks": rev["completed_tasks"],
            "remaining_tasks": rev["remaining_tasks"],
            "modified_files": rev["modified_files"],
            "dependencies": rev["dependencies"],
        },
        checkpoint_id=checkpoint_id,
    )


def delete_checkpoint(store, checkpoint_id):
    with store.transaction():
        store.db.execute("DELETE FROM checkpoints WHERE id=?", (int(checkpoint_id),))


def attach_proposal(store, checkpoint_id, spec, *, grant_id=None):
    """Store an agent continuation proposal separately from checkpoint text."""
    from .autonomy import validate_spec

    validated = validate_spec(spec)
    cp = get_checkpoint(store, checkpoint_id)
    if not cp or not cp["latest_revision"]:
        raise ValueError("checkpoint or latest revision not found")
    rev = cp["latest_revision"]
    now = stamp()
    with store.transaction():
        cur = store.db.execute(
            """INSERT INTO continuation_proposals(
                checkpoint_id, revision_id, revision_digest, agent_name, session_id,
                executable, argv_json, project_path, working_dir, prompt,
                required_env_json, required_files_json, requires_desktop, requires_network,
                auth_check_argv_json, expected_completion, progress_summary,
                remaining_tasks_json, timeout_sec, status, grant_id, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                cp["id"],
                rev["id"],
                rev["digest"],
                validated.agent_name,
                validated.session_id,
                validated.executable,
                json.dumps(list(validated.argv), ensure_ascii=False),
                validated.project_dir,
                validated.working_dir,
                validated.continuation_prompt,
                json.dumps(list(validated.required_env), ensure_ascii=False),
                json.dumps(list(validated.required_files), ensure_ascii=False),
                int(validated.requires_desktop),
                int(validated.requires_network),
                json.dumps(list(validated.auth_check_argv), ensure_ascii=False)
                if validated.auth_check_argv
                else None,
                validated.expected_completion,
                validated.progress_summary,
                json.dumps(list(validated.remaining_tasks), ensure_ascii=False),
                validated.timeout_sec,
                "proposed",
                grant_id,
                now,
                now,
            ),
        )
        proposal_id = cur.lastrowid
    store.audit(
        validated.agent_name,
        "proposal_registered",
        "continuation_proposal",
        str(proposal_id),
        details={"checkpoint_id": cp["id"], "session_id": validated.session_id},
    )
    return proposal_id


def _row_to_proposal(row):
    return {
        "id": row[0],
        "checkpoint_id": row[1],
        "revision_id": row[2],
        "revision_digest": row[3],
        "agent_name": row[4],
        "session_id": row[5],
        "executable": row[6],
        "argv": json.loads(row[7]),
        "project_path": row[8],
        "working_dir": row[9],
        "prompt": row[10],
        "required_env": json.loads(row[11]),
        "required_files": json.loads(row[12]),
        "requires_desktop": bool(row[13]),
        "requires_network": bool(row[14]),
        "auth_check_argv": json.loads(row[15]) if row[15] else None,
        "expected_completion": row[16],
        "progress_summary": row[17],
        "remaining_tasks": json.loads(row[18]),
        "timeout_sec": row[19],
        "status": row[20],
        "grant_id": row[21],
        "approval_digest": row[22],
        "created_at": row[23],
        "updated_at": row[24],
        "revoked_at": row[25],
    }


_PROPOSAL_COLS = """
    id, checkpoint_id, revision_id, revision_digest, agent_name, session_id,
    executable, argv_json, project_path, working_dir, prompt,
    required_env_json, required_files_json, requires_desktop, requires_network,
    auth_check_argv_json, expected_completion, progress_summary,
    remaining_tasks_json, timeout_sec, status, grant_id, approval_digest,
    created_at, updated_at, revoked_at
"""


def get_proposal(store, proposal_id):
    row = store.db.execute(
        f"SELECT {_PROPOSAL_COLS} FROM continuation_proposals WHERE id=?",
        (int(proposal_id),),
    ).fetchone()
    return _row_to_proposal(row) if row else None


def list_proposals(store, *, checkpoint_id=None, status=None, limit=100):
    clauses, args = [], []
    if checkpoint_id is not None:
        clauses.append("checkpoint_id=?")
        args.append(int(checkpoint_id))
    if status is not None:
        clauses.append("status=?")
        args.append(str(status))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    args.append(limit)
    rows = store.db.execute(
        f"SELECT {_PROPOSAL_COLS} FROM continuation_proposals {where} ORDER BY id DESC LIMIT ?",
        args,
    ).fetchall()
    return [_row_to_proposal(row) for row in rows]


def revoke_proposal(store, proposal_id, actor="user"):
    now = stamp()
    with store.transaction():
        store.db.execute(
            "UPDATE continuation_proposals SET status='revoked', revoked_at=?, updated_at=? WHERE id=?",
            (now, now, int(proposal_id)),
        )
        store.db.execute(
            """UPDATE continuation_runs
               SET state='cancelled', state_reason='proposal_revoked', finished_at=COALESCE(finished_at, strftime('%s','now'))
               WHERE proposal_id=? AND state IN (
                   'created','waiting_for_approval','approved','waiting_for_current_jobs',
                   'waiting_for_shutdown','waiting_for_restart','waiting_for_boot',
                   'waiting_for_user_session','waiting_for_dependencies'
               )""",
            (int(proposal_id),),
        )
    store.audit(actor, "proposal_revoked", "continuation_proposal", str(proposal_id))


def export_checkpoint(store, checkpoint_id, dest_path):
    """Export a redacted checkpoint snapshot without overwriting existing files."""
    from .autonomy import redact_argv, redact_text

    cp = get_checkpoint(store, checkpoint_id)
    if not cp:
        raise ValueError("checkpoint not found")
    rev = cp["latest_revision"] or {}
    proposals = list_proposals(store, checkpoint_id=checkpoint_id, limit=10)
    payload = {
        "format": "deskrelay-checkpoint-v2",
        "exported_at": stamp(),
        "project_path": cp["project_path"],
        "project_name": cp["project_name"],
        "agent_name": cp["agent_name"],
        "session_id": cp["session_id"],
        "revision": {
            "objective": redact_text(rev.get("objective", "")),
            "execution_state": rev.get("execution_state", "in_progress"),
            "completed_tasks": [redact_text(x) for x in rev.get("completed_tasks", [])],
            "remaining_tasks": [redact_text(x) for x in rev.get("remaining_tasks", [])],
            "decisions": redact_text(rev.get("decisions", "")),
            "known_problems": redact_text(rev.get("known_problems", "")),
            "failed_attempts": redact_text(rev.get("failed_attempts", "")),
            "test_results": redact_text(rev.get("test_results", "")),
            "modified_files": rev.get("modified_files", []),
            "dependencies": rev.get("dependencies", []),
            "next_action": redact_text(rev.get("next_action", "")),
            "issues": redact_text(rev.get("issues", "")),
            "done": redact_text(rev.get("done", "")),
            "current": redact_text(rev.get("current", "")),
        },
        "proposals_reference_only": [
            {
                "agent_name": p["agent_name"],
                "session_id": p["session_id"],
                "executable": p["executable"],
                "argv_redacted": redact_argv(p["argv"]),
                "working_dir": p["working_dir"],
                "status": "unapproved_reference_only",
            }
            for p in proposals
        ],
    }
    content = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    fd = os.open(dest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(content)
    return str(dest_path)


def import_checkpoint(store, source_path):
    """Import checkpoint notes ONLY. Any embedded commands or proposals are stripped."""
    raw = Path(source_path).read_bytes()
    if len(raw) > MAX_BYTES * 2:
        raise ValueError("checkpoint import file is too large")
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("invalid checkpoint import format")
    rev = data.get("revision") if isinstance(data.get("revision"), dict) else data
    cleaned = {
        "project_path": data.get("project_path") or data.get("project") or "",
        "project_name": data.get("project_name") or data.get("name") or "",
        "agent_name": data.get("agent_name") or data.get("agent") or "",
        "session_id": data.get("session_id") or data.get("reference") or "",
        "objective": rev.get("objective") or rev.get("current") or "",
        "execution_state": rev.get("execution_state") or "in_progress",
        "completed_tasks": rev.get("completed_tasks") or [],
        "remaining_tasks": rev.get("remaining_tasks") or [],
        "decisions": rev.get("decisions") or "",
        "known_problems": rev.get("known_problems") or "",
        "failed_attempts": rev.get("failed_attempts") or "",
        "test_results": rev.get("test_results") or "",
        "modified_files": rev.get("modified_files") or [],
        "dependencies": rev.get("dependencies") or [],
        "next_action": rev.get("next_action") or rev.get("next") or "",
        "issues": rev.get("issues") or "",
        "done": rev.get("done") or "",
        "current": rev.get("current") or rev.get("objective") or "",
    }
    return save_v2(store, cleaned)
