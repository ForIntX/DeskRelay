"""Per-agent token permissions, scoping, limits, expiration, revocation and audit logging."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from ..core.store import stamp


class PermissionLevel(str, Enum):
    """Configurable permission tiers. All elevated tiers are disabled by default."""

    READ_ONLY = "read_only"
    APPROVAL_REQUIRED = "approval_required"
    TRUSTED_WORKFLOW = "trusted_workflow"
    FULL_ACCESS_WORKFLOW = "full_access_workflow"


LEVEL_LABELS = {
    PermissionLevel.READ_ONLY: "Salt okunur",
    PermissionLevel.APPROVAL_REQUIRED: "Onay gerekli",
    PermissionLevel.TRUSTED_WORKFLOW: "Güvenilir iş akışı",
    PermissionLevel.FULL_ACCESS_WORKFLOW: "Tam erişim · yetkili iş akışı",
}

READ_ACTIONS = frozenset(
    {
        "read_context",
        "list_checkpoints",
        "read_workflow",
        "read_diagnostics",
    }
)

PROPOSE_ACTIONS = frozenset(
    {
        "save_context",
        "update_progress",
        "register_proposal",
        "request_action",
        "report_result",
        "cancel_pending",
    }
)

WORKFLOW_EXEC_ACTIONS = frozenset(
    {
        "execute_workflow_step",
        "start_workflow",
        "execute_continuation",
        "resume_workflow",
    }
)

POWER_ACTION_TYPES = frozenset({"notify", "lock", "sleep", "restart", "shutdown"})

# Agents can NEVER modify, create, read or elevate grants.
FORBIDDEN_AGENT_ACTIONS = frozenset(
    {
        "manage_grants",
        "create_grant",
        "revoke_grant",
        "elevate_permission",
        "change_permission",
        "modify_settings",
        "disable_emergency_stop",
    }
)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _normalize_path(path: str | Path) -> str:
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def _path_is_allowed(target: str | Path, allowed: tuple[str, ...]) -> bool:
    if not allowed:
        return False
    norm_target = Path(_normalize_path(target))
    for root in allowed:
        norm_root = Path(_normalize_path(root))
        if norm_target == norm_root or norm_root in norm_target.parents:
            return True
    return False


def _exe_is_allowed(executable: str | Path, allowed: tuple[str, ...]) -> bool:
    if not allowed:
        return True
    norm_exe = os.path.normcase(str(Path(executable).expanduser()))
    exe_name = Path(norm_exe).name
    for entry in allowed:
        norm_entry = os.path.normcase(str(Path(entry).expanduser()))
        if norm_exe == norm_entry or (os.sep not in entry and exe_name == norm_entry):
            return True
    return False


@dataclass(frozen=True)
class Grant:
    """Scoped, revocable authorization issued exclusively by the user."""

    id: int
    agent_name: str
    permission_level: PermissionLevel
    project_paths: tuple[str, ...]
    allowed_executables: tuple[str, ...]
    workflow_id: int | None
    one_time: bool
    max_executions: int
    executions_used: int
    max_restarts: int
    restarts_used: int
    max_runtime_sec: int
    allow_power_actions: tuple[str, ...]
    expires_at: float | None
    revoked_at: str | None
    created_at: str
    last_used_at: str | None

    @property
    def is_expired(self) -> bool:
        return self.expires_at is not None and time.time() >= self.expires_at

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    @property
    def is_active(self) -> bool:
        return (
            not self.is_revoked
            and not self.is_expired
            and self.executions_used < self.max_executions
        )

    def to_public_dict(self) -> dict[str, Any]:
        """Return grant metadata without token hash or secrets."""
        return {
            "id": self.id,
            "agent_name": self.agent_name,
            "permission_level": self.permission_level.value,
            "project_paths": list(self.project_paths),
            "allowed_executables": list(self.allowed_executables),
            "workflow_id": self.workflow_id,
            "one_time": self.one_time,
            "max_executions": self.max_executions,
            "executions_used": self.executions_used,
            "max_restarts": self.max_restarts,
            "restarts_used": self.restarts_used,
            "max_runtime_sec": self.max_runtime_sec,
            "allow_power_actions": list(self.allow_power_actions),
            "expires_at": self.expires_at,
            "revoked_at": self.revoked_at,
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
            "active": self.is_active,
        }


@dataclass(frozen=True)
class AuthDecision:
    allowed: bool
    requires_approval: bool
    reason: str
    effective_level: PermissionLevel


_GRANT_COLS = """
    id, agent_name, permission_level, project_paths_json, allowed_executables_json,
    workflow_id, one_time, max_executions, executions_used, max_restarts, restarts_used,
    max_runtime_sec, allow_power_actions_json, expires_at, revoked_at, created_at, last_used_at
"""


def _row_to_grant(row) -> Grant:
    return Grant(
        id=row[0],
        agent_name=row[1],
        permission_level=PermissionLevel(row[2]),
        project_paths=tuple(json.loads(row[3])),
        allowed_executables=tuple(json.loads(row[4])),
        workflow_id=row[5],
        one_time=bool(row[6]),
        max_executions=int(row[7]),
        executions_used=int(row[8]),
        max_restarts=int(row[9]),
        restarts_used=int(row[10]),
        max_runtime_sec=int(row[11]),
        allow_power_actions=tuple(json.loads(row[12])),
        expires_at=row[13],
        revoked_at=row[14],
        created_at=row[15],
        last_used_at=row[16],
    )


def create_grant(
    store,
    *,
    agent_name: str,
    permission_level: PermissionLevel | str,
    project_paths: list[str] | tuple[str, ...],
    allowed_executables: list[str] | tuple[str, ...] = (),
    workflow_id: int | None = None,
    one_time: bool = False,
    max_executions: int = 10,
    max_restarts: int = 1,
    max_runtime_sec: int = 3600,
    allow_power_actions: list[str] | tuple[str, ...] = (),
    expires_in_sec: float | None = None,
    actor: str = "user",
) -> tuple[Grant, str]:
    """Create a new scoped agent grant and return (grant, raw_token_once)."""
    agent = str(agent_name or "").strip()
    if not agent or len(agent) > 120 or not agent.isprintable():
        raise ValueError("Invalid agent_name")
    level = PermissionLevel(permission_level)
    if not project_paths:
        raise ValueError("At least one project path is required")
    norm_projects = [str(Path(p).expanduser().resolve()) for p in project_paths]
    norm_execs = [str(e).strip() for e in allowed_executables if str(e).strip()]
    power = [str(p).strip().lower() for p in allow_power_actions if str(p).strip()]
    if any(p not in POWER_ACTION_TYPES for p in power):
        raise ValueError("Invalid power action in grant")
    max_exec = max(1, int(max_executions))
    if one_time:
        max_exec = 1
    max_rst = max(0, int(max_restarts))
    max_rt = max(10, int(max_runtime_sec))
    expires_at = (time.time() + float(expires_in_sec)) if expires_in_sec else None
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token)
    now = stamp()
    with store.transaction():
        cur = store.db.execute(
            """INSERT INTO agent_grants(
                agent_name, token_hash, permission_level, project_paths_json,
                allowed_executables_json, workflow_id, one_time, max_executions,
                executions_used, max_restarts, restarts_used, max_runtime_sec,
                allow_power_actions_json, expires_at, created_at
            ) VALUES (?,?,?,?,?,?,?,?,0,?,0,?,?,?,?)""",
            (
                agent,
                token_hash,
                level.value,
                json.dumps(norm_projects, ensure_ascii=False),
                json.dumps(norm_execs, ensure_ascii=False),
                workflow_id,
                int(one_time),
                max_exec,
                max_rst,
                max_rt,
                json.dumps(power),
                expires_at,
                now,
            ),
        )
        grant_id = cur.lastrowid
    store.audit(
        actor,
        "grant_created",
        "agent_grant",
        str(grant_id),
        details={"agent_name": agent, "level": level.value, "projects": norm_projects},
    )
    return get_grant(store, grant_id), raw_token


def get_grant(store, grant_id: int) -> Grant | None:
    row = store.db.execute(
        f"SELECT {_GRANT_COLS} FROM agent_grants WHERE id=?", (int(grant_id),)
    ).fetchone()
    return _row_to_grant(row) if row else None


def list_grants(store, *, include_revoked: bool = True) -> list[Grant]:
    where = "" if include_revoked else "WHERE revoked_at IS NULL"
    rows = store.db.execute(f"SELECT {_GRANT_COLS} FROM agent_grants {where} ORDER BY id DESC").fetchall()
    return [_row_to_grant(row) for row in rows]


def authenticate(store, raw_token: str | None) -> Grant | None:
    """Verify a raw agent token against stored SHA-256 hashes."""
    if not raw_token or not raw_token.strip():
        return None
    digest = _hash_token(raw_token.strip())
    row = store.db.execute(
        f"SELECT {_GRANT_COLS}, token_hash FROM agent_grants WHERE token_hash=?",
        (digest,),
    ).fetchone()
    if not row or not hmac.compare_digest(row[-1], digest):
        store.audit("agent", "auth_failed", "agent_grant", "", status="denied")
        raise PermissionError("Invalid agent token")
    grant = _row_to_grant(row[:-1])
    if grant.is_revoked:
        store.audit(grant.agent_name, "auth_revoked", "agent_grant", str(grant.id), status="denied")
        raise PermissionError("Agent grant has been revoked")
    if grant.is_expired:
        store.audit(grant.agent_name, "auth_expired", "agent_grant", str(grant.id), status="denied")
        raise PermissionError("Agent grant has expired")
    with store.db:
        store.db.execute(
            "UPDATE agent_grants SET last_used_at=? WHERE id=?", (stamp(), grant.id)
        )
    return grant


def authorize(
    store,
    grant: Grant | None,
    action: str,
    *,
    project_path: str | Path | None = None,
    executable: str | Path | None = None,
    workflow_id: int | None = None,
    power_action: str | None = None,
    needs_restart: bool = False,
    runtime_sec: int | None = None,
    actor: str | None = None,
) -> AuthDecision:
    """Enforce permission tier, scope, limits and anti-self-elevation rules."""
    who = actor or (grant.agent_name if grant else "unauthenticated")

    def deny(reason: str, level: PermissionLevel) -> AuthDecision:
        store.audit(
            who,
            f"authz:{action}",
            "permission",
            str(grant.id if grant else "none"),
            status="denied",
            details={"reason": reason},
        )
        return AuthDecision(False, False, reason, level)

    def allow(reason: str, level: PermissionLevel, *, requires_approval: bool = False) -> AuthDecision:
        store.audit(
            who,
            f"authz:{action}",
            "permission",
            str(grant.id if grant else "none"),
            status="approval_required" if requires_approval else "allowed",
            details={"reason": reason},
        )
        return AuthDecision(True, requires_approval, reason, level)

    # Hard block: no agent can ever manage or escalate its own permissions.
    if action in FORBIDDEN_AGENT_ACTIONS:
        return deny("Agents cannot modify permissions or security settings", PermissionLevel.READ_ONLY)

    # Unauthenticated calls are strictly capped at read-only or approval-required proposals.
    if grant is None:
        if action in READ_ACTIONS:
            return allow("Read allowed without elevated token", PermissionLevel.READ_ONLY)
        if action in PROPOSE_ACTIONS:
            return allow(
                "Proposal allowed but requires explicit user approval",
                PermissionLevel.APPROVAL_REQUIRED,
                requires_approval=True,
            )
        return deny(
            "Authentication token required for autonomous execution or power actions",
            PermissionLevel.APPROVAL_REQUIRED,
        )

    # Re-read live DB state so revocation takes effect immediately.
    live = get_grant(store, grant.id)
    if live is None or live.is_revoked:
        return deny("Grant has been revoked", PermissionLevel.READ_ONLY)
    if live.is_expired:
        return deny("Grant has expired", PermissionLevel.READ_ONLY)
    level = live.permission_level

    # Project scope enforcement applies to every non-diagnostic action.
    if project_path is not None and action != "read_diagnostics":
        if not _path_is_allowed(project_path, live.project_paths):
            return deny("Project directory is outside this grant's scope", level)

    # Workflow scope enforcement when pinned.
    if live.workflow_id is not None and workflow_id is not None and live.workflow_id != workflow_id:
        return deny("Workflow is outside this grant's scope", level)

    # Executable allowlist enforcement.
    if executable is not None and not _exe_is_allowed(executable, live.allowed_executables):
        return deny("Executable is not allowed by this grant", level)

    if action in READ_ACTIONS:
        return allow("Read permitted by grant", level)

    if level == PermissionLevel.READ_ONLY:
        return deny("Read-only grant cannot write, propose or execute", level)

    if level == PermissionLevel.APPROVAL_REQUIRED:
        if action in PROPOSE_ACTIONS:
            return allow(
                "Action requires explicit user approval",
                level,
                requires_approval=True,
            )
        return deny("Grant level requires user approval before execution", level)

    # TRUSTED_WORKFLOW and FULL_ACCESS_WORKFLOW enforce execution/restart/runtime limits.
    if live.executions_used >= live.max_executions:
        return deny("Grant maximum execution count reached", level)
    if needs_restart and live.restarts_used >= live.max_restarts:
        return deny("Grant maximum restart count reached", level)
    if runtime_sec is not None and runtime_sec > live.max_runtime_sec:
        return deny("Requested runtime exceeds grant maximum", level)

    if action in PROPOSE_ACTIONS:
        if action == "request_action" and power_action:
            if power_action not in POWER_ACTION_TYPES:
                return deny(f"Invalid power action: {power_action}", level)
            if power_action != "notify" and power_action not in live.allow_power_actions:
                if level == PermissionLevel.TRUSTED_WORKFLOW:
                    return allow(
                        "Power action not pre-authorized; user approval required",
                        level,
                        requires_approval=True,
                    )
                return deny(f"Power action '{power_action}' is not permitted by this grant", level)
        return allow("Permitted by workflow grant", level)

    if action in WORKFLOW_EXEC_ACTIONS:
        if power_action and power_action != "notify" and power_action not in live.allow_power_actions:
            return deny(f"Power action '{power_action}' is not permitted by this grant", level)
        return allow("Authorized workflow execution permitted", level)

    if action == "power_action":
        if not power_action or power_action not in POWER_ACTION_TYPES:
            return deny("Invalid power action", level)
        if power_action == "notify":
            return allow("Notification permitted", level)
        if level == PermissionLevel.FULL_ACCESS_WORKFLOW and power_action in live.allow_power_actions:
            return allow("Authorized power action permitted by full-access workflow grant", level)
        if level == PermissionLevel.TRUSTED_WORKFLOW and power_action in live.allow_power_actions:
            return allow("Authorized power action permitted by trusted workflow grant", level)
        return deny(f"Power action '{power_action}' is not permitted by this grant", level)

    return deny(f"Unknown action: {action}", level)


def consume_execution(store, grant_id: int, *, restart: bool = False) -> Grant:
    """Atomically consume one execution (and optionally one restart) from a grant."""
    with store.transaction():
        row = store.db.execute(
            f"SELECT {_GRANT_COLS} FROM agent_grants WHERE id=?", (int(grant_id),)
        ).fetchone()
        if not row:
            raise PermissionError("Grant not found")
        grant = _row_to_grant(row)
        if grant.is_revoked or grant.is_expired:
            raise PermissionError("Grant is no longer active")
        if grant.executions_used >= grant.max_executions:
            raise PermissionError("Grant execution limit reached")
        if restart and grant.restarts_used >= grant.max_restarts:
            raise PermissionError("Grant restart limit reached")
        new_exec = grant.executions_used + 1
        new_rst = grant.restarts_used + (1 if restart else 0)
        revoked_at = stamp() if (grant.one_time or new_exec >= grant.max_executions) else None
        store.db.execute(
            """UPDATE agent_grants
               SET executions_used=?, restarts_used=?, last_used_at=?,
                   revoked_at=COALESCE(revoked_at, ?)
               WHERE id=?""",
            (new_exec, new_rst, stamp(), revoked_at, grant.id),
        )
    return get_grant(store, grant.id)


def revoke_grant(store, grant_id: int, *, actor: str = "user") -> None:
    """Immediately revoke a grant and cancel unstarted continuation runs tied to it."""
    now = stamp()
    with store.transaction():
        store.db.execute(
            "UPDATE agent_grants SET revoked_at=COALESCE(revoked_at, ?) WHERE id=?",
            (now, int(grant_id)),
        )
        store.db.execute(
            """UPDATE continuation_runs
               SET state='cancelled', state_reason='grant_revoked',
                   finished_at=COALESCE(finished_at, ?)
               WHERE proposal_id IN (SELECT id FROM continuation_proposals WHERE grant_id=?)
                 AND state IN (
                     'created','waiting_for_approval','approved','waiting_for_current_jobs',
                     'waiting_for_shutdown','waiting_for_restart','waiting_for_boot',
                     'waiting_for_user_session','waiting_for_dependencies'
                 )""",
            (time.time(), int(grant_id)),
        )
    store.audit(actor, "grant_revoked", "agent_grant", str(grant_id))


def revoke_all_grants(store, *, actor: str = "user") -> int:
    """Immediately revoke every active agent grant."""
    now = stamp()
    with store.transaction():
        cur = store.db.execute(
            "UPDATE agent_grants SET revoked_at=? WHERE revoked_at IS NULL",
            (now,),
        )
        count = cur.rowcount
        store.db.execute(
            """UPDATE continuation_runs
               SET state='cancelled', state_reason='all_grants_revoked',
                   finished_at=COALESCE(finished_at, ?)
               WHERE state IN (
                   'created','waiting_for_approval','approved','waiting_for_current_jobs',
                   'waiting_for_shutdown','waiting_for_restart','waiting_for_boot',
                   'waiting_for_user_session','waiting_for_dependencies'
               )""",
            (time.time(),),
        )
    store.audit(actor, "all_grants_revoked", "agent_grant", "*", details={"count": count})
    return count
