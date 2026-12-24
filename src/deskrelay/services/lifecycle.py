"""Persistent 16-state one-time continuation lifecycle manager."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from collections.abc import Callable
from enum import Enum
from typing import Any

import psutil

from ..core import memory
from ..core.autonomy import ExecutionMode, parse_mode, redact_argv, redact_text
from ..core.environment import external_env, external_program
from ..core.store import stamp
from ..diagnostics import failure, log
from . import permissions, preflight, restart


class RunState(str, Enum):
    """Exact continuation lifecycle states."""

    CREATED = "created"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    APPROVED = "approved"
    WAITING_FOR_CURRENT_JOBS = "waiting_for_current_jobs"
    WAITING_FOR_SHUTDOWN = "waiting_for_shutdown"
    WAITING_FOR_RESTART = "waiting_for_restart"
    WAITING_FOR_BOOT = "waiting_for_boot"
    WAITING_FOR_USER_SESSION = "waiting_for_user_session"
    WAITING_FOR_DEPENDENCIES = "waiting_for_dependencies"
    STARTING = "starting"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    INTERRUPTED = "interrupted"


TERMINAL_STATES = frozenset(
    {
        RunState.COMPLETED,
        RunState.FAILED,
        RunState.CANCELLED,
        RunState.EXPIRED,
        RunState.INTERRUPTED,
    }
)

ACTIVE_NON_TERMINAL_STATES = tuple(s.value for s in RunState if s not in TERMINAL_STATES)

VALID_TRANSITIONS: dict[RunState, frozenset[RunState]] = {
    RunState.CREATED: frozenset(
        {
            RunState.WAITING_FOR_APPROVAL,
            RunState.APPROVED,
            RunState.CANCELLED,
            RunState.EXPIRED,
            RunState.FAILED,
        }
    ),
    RunState.WAITING_FOR_APPROVAL: frozenset(
        {
            RunState.APPROVED,
            RunState.CANCELLED,
            RunState.EXPIRED,
            RunState.FAILED,
        }
    ),
    RunState.APPROVED: frozenset(
        {
            RunState.WAITING_FOR_CURRENT_JOBS,
            RunState.WAITING_FOR_SHUTDOWN,
            RunState.WAITING_FOR_RESTART,
            RunState.WAITING_FOR_DEPENDENCIES,
            RunState.WAITING_FOR_USER_SESSION,
            RunState.CANCELLED,
            RunState.EXPIRED,
            RunState.FAILED,
        }
    ),
    RunState.WAITING_FOR_CURRENT_JOBS: frozenset(
        {
            RunState.WAITING_FOR_SHUTDOWN,
            RunState.WAITING_FOR_RESTART,
            RunState.WAITING_FOR_DEPENDENCIES,
            RunState.WAITING_FOR_USER_SESSION,
            RunState.CANCELLED,
            RunState.EXPIRED,
            RunState.FAILED,
        }
    ),
    RunState.WAITING_FOR_SHUTDOWN: frozenset(
        {
            RunState.WAITING_FOR_BOOT,
            RunState.CANCELLED,
            RunState.EXPIRED,
            RunState.FAILED,
            RunState.INTERRUPTED,
        }
    ),
    RunState.WAITING_FOR_RESTART: frozenset(
        {
            RunState.WAITING_FOR_BOOT,
            RunState.CANCELLED,
            RunState.EXPIRED,
            RunState.FAILED,
            RunState.INTERRUPTED,
        }
    ),
    RunState.WAITING_FOR_BOOT: frozenset(
        {
            RunState.WAITING_FOR_APPROVAL,
            RunState.WAITING_FOR_USER_SESSION,
            RunState.WAITING_FOR_DEPENDENCIES,
            RunState.CANCELLED,
            RunState.EXPIRED,
            RunState.FAILED,
            RunState.INTERRUPTED,
        }
    ),
    RunState.WAITING_FOR_USER_SESSION: frozenset(
        {
            RunState.WAITING_FOR_APPROVAL,
            RunState.WAITING_FOR_DEPENDENCIES,
            RunState.CANCELLED,
            RunState.EXPIRED,
            RunState.FAILED,
            RunState.INTERRUPTED,
        }
    ),
    RunState.WAITING_FOR_DEPENDENCIES: frozenset(
        {
            RunState.WAITING_FOR_USER_SESSION,
            RunState.WAITING_FOR_APPROVAL,
            RunState.STARTING,
            RunState.CANCELLED,
            RunState.EXPIRED,
            RunState.FAILED,
            RunState.INTERRUPTED,
        }
    ),
    RunState.STARTING: frozenset(
        {
            RunState.RUNNING,
            RunState.FAILED,
            RunState.INTERRUPTED,
            RunState.CANCELLED,
        }
    ),
    RunState.RUNNING: frozenset(
        {
            RunState.COMPLETED,
            RunState.FAILED,
            RunState.CANCELLED,
            RunState.INTERRUPTED,
        }
    ),
    RunState.COMPLETED: frozenset(),
    RunState.FAILED: frozenset(),
    RunState.CANCELLED: frozenset(),
    RunState.EXPIRED: frozenset(),
    RunState.INTERRUPTED: frozenset(),
}

STATE_LABELS = {
    RunState.CREATED: "Oluşturuldu",
    RunState.WAITING_FOR_APPROVAL: "Onay bekleniyor",
    RunState.APPROVED: "Onaylandı",
    RunState.WAITING_FOR_CURRENT_JOBS: "Mevcut işler bekleniyor",
    RunState.WAITING_FOR_SHUTDOWN: "Kapatma bekleniyor",
    RunState.WAITING_FOR_RESTART: "Yeniden başlatma bekleniyor",
    RunState.WAITING_FOR_BOOT: "Açılış bekleniyor",
    RunState.WAITING_FOR_USER_SESSION: "Kullanıcı oturumu bekleniyor",
    RunState.WAITING_FOR_DEPENDENCIES: "Bağımlılıklar bekleniyor",
    RunState.STARTING: "Başlatılıyor",
    RunState.RUNNING: "Çalışıyor",
    RunState.COMPLETED: "Tamamlandı",
    RunState.FAILED: "Başarısız",
    RunState.CANCELLED: "İptal edildi",
    RunState.EXPIRED: "Süresi doldu",
    RunState.INTERRUPTED: "Kesintiye uğradı",
}

_RUN_COLS = """
    id, proposal_id, workflow_id, workflow_step_id, execution_mode, state, state_reason,
    approval_digest, approved_at, approved_by, boot_id_before, power_action,
    requested_at, expires_at, claimed_at, started_at, finished_at,
    pid, pid_create_time, exit_code, retry_count, max_retries,
    restart_count, max_restarts, timeout_sec, result_summary, report_json
"""


def _row_to_run(row) -> dict[str, Any]:
    try:
        report = json.loads(row[26]) if row[26] else {}
    except ValueError:
        report = {}
    return {
        "id": row[0],
        "proposal_id": row[1],
        "workflow_id": row[2],
        "workflow_step_id": row[3],
        "execution_mode": row[4],
        "state": row[5],
        "state_reason": row[6],
        "approval_digest": row[7],
        "approved_at": row[8],
        "approved_by": row[9],
        "boot_id_before": row[10],
        "power_action": row[11],
        "requested_at": row[12],
        "expires_at": row[13],
        "claimed_at": row[14],
        "started_at": row[15],
        "finished_at": row[16],
        "pid": row[17],
        "pid_create_time": row[18],
        "exit_code": row[19],
        "retry_count": row[20],
        "max_retries": row[21],
        "restart_count": row[22],
        "max_restarts": row[23],
        "timeout_sec": row[24],
        "result_summary": row[25],
        "report": report,
    }


def compute_approval_digest(proposal: dict[str, Any]) -> str:
    """Compute immutable SHA-256 binding a run's approval to exact command & checkpoint."""
    canonical = {
        "agent_name": proposal.get("agent_name", ""),
        "session_id": proposal.get("session_id", ""),
        "executable": proposal.get("executable", ""),
        "argv": list(proposal.get("argv") or []),
        "project_path": proposal.get("project_path", ""),
        "working_dir": proposal.get("working_dir", ""),
        "prompt": proposal.get("prompt", ""),
        "revision_digest": proposal.get("revision_digest", ""),
        "requires_desktop": bool(proposal.get("requires_desktop", False)),
        "requires_network": bool(proposal.get("requires_network", False)),
        "required_env": list(proposal.get("required_env") or []),
        "required_files": list(proposal.get("required_files") or []),
    }
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class ContinuationManager:
    """Manage durable, single-execution AI continuation runs with crash recovery."""

    def __init__(self, store, *, notifier=None):
        self.store = store
        self.notifier = notifier

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        row = self.store.db.execute(
            f"SELECT {_RUN_COLS} FROM continuation_runs WHERE id=?", (int(run_id),)
        ).fetchone()
        return _row_to_run(row) if row else None

    def list_runs(
        self,
        *,
        states: tuple[str, ...] | list[str] | None = None,
        workflow_id: int | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses, args = [], []
        if states:
            placeholders = ",".join("?" for _ in states)
            clauses.append(f"state IN ({placeholders})")
            args.extend(states)
        if workflow_id is not None:
            clauses.append("workflow_id=?")
            args.append(int(workflow_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(limit)
        rows = self.store.db.execute(
            f"SELECT {_RUN_COLS} FROM continuation_runs {where} ORDER BY id DESC LIMIT ?",
            args,
        ).fetchall()
        return [_row_to_run(row) for row in rows]

    def _transition(
        self,
        run_id: int,
        new_state: RunState,
        reason: str = "",
        *,
        extra: dict[str, Any] | None = None,
        actor: str = "system",
    ) -> dict[str, Any]:
        safe_reason = redact_text(reason)[:500]
        with self.store.transaction():
            row = self.store.db.execute(
                f"SELECT {_RUN_COLS} FROM continuation_runs WHERE id=?", (int(run_id),)
            ).fetchone()
            if not row:
                raise ValueError(f"Continuation run #{run_id} not found")
            current = RunState(row[5])
            if new_state != current and new_state not in VALID_TRANSITIONS[current]:
                raise ValueError(f"Invalid transition from {current.value} to {new_state.value}")
            updates = {"state": new_state.value, "state_reason": safe_reason}
            if new_state in TERMINAL_STATES and row[16] is None:
                updates["finished_at"] = time.time()
            if extra:
                updates.update(extra)
            cols = ", ".join(f"{k}=?" for k in updates)
            self.store.db.execute(
                f"UPDATE continuation_runs SET {cols} WHERE id=?",
                (*updates.values(), int(run_id)),
            )
        self.store.audit(
            actor,
            f"run:{new_state.value}",
            "continuation_run",
            str(run_id),
            status="ok" if new_state != RunState.FAILED else "error",
            details={"from": current.value, "reason": safe_reason},
        )
        return self.get_run(run_id)

    def _emit(self, event: str, title: str, message: str):
        if self.notifier is not None:
            try:
                self.notifier.notify(event, title, message)
            except Exception:
                pass

    def create_run(
        self,
        proposal_id: int,
        *,
        execution_mode: ExecutionMode | str | None = None,
        workflow_id: int | None = None,
        workflow_step_id: int | None = None,
        power_action: str = "",
        ttl_sec: int = 86400,
        max_restarts: int | None = None,
        max_retries: int | None = None,
        auto_approve: bool = False,
        actor: str = "user",
    ) -> dict[str, Any]:
        proposal = memory.get_proposal(self.store, proposal_id)
        if not proposal:
            raise ValueError("Proposal not found")
        if proposal.get("status") == "revoked" or proposal.get("revoked_at"):
            raise ValueError("Cannot schedule a revoked proposal")
        mode = parse_mode(
            execution_mode if execution_mode is not None else self.store.get("autonomy_mode", "manual")
        )
        digest = compute_approval_digest(proposal)
        now = time.time()
        expires_at = now + max(60, int(ttl_sec))
        max_rst = (
            int(max_restarts)
            if max_restarts is not None
            else int(self.store.get("autonomy_max_restarts", 2))
        )
        max_rty = (
            int(max_retries)
            if max_retries is not None
            else int(self.store.get("autonomy_max_retries", 2))
        )
        timeout_sec = int(proposal.get("timeout_sec") or self.store.get("autonomy_default_timeout", 3600))
        with self.store.transaction():
            cur = self.store.db.execute(
                """INSERT INTO continuation_runs(
                    proposal_id, workflow_id, workflow_step_id, execution_mode, state,
                    state_reason, approval_digest, power_action, requested_at, expires_at,
                    max_retries, max_restarts, timeout_sec
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(proposal_id),
                    workflow_id,
                    workflow_step_id,
                    mode.value,
                    RunState.CREATED.value,
                    "registered",
                    digest,
                    power_action,
                    now,
                    expires_at,
                    max(0, max_rty),
                    max(0, max_rst),
                    max(10, timeout_sec),
                ),
            )
            run_id = cur.lastrowid
        self.store.audit(
            actor,
            "run_created",
            "continuation_run",
            str(run_id),
            details={"proposal_id": proposal_id, "mode": mode.value},
        )
        self._emit(
            "continuation_registered",
            "DeskRelay",
            f"AI continuation registered for {proposal['agent_name']} ({proposal['session_id']}).",
        )
        if auto_approve and mode != ExecutionMode.MANUAL:
            return self.approve_run(run_id, actor=actor)
        return self._transition(
            run_id, RunState.WAITING_FOR_APPROVAL, "awaiting_user_approval", actor=actor
        )

    def approve_run(self, run_id: int, *, actor: str = "user") -> dict[str, Any]:
        run = self.get_run(run_id)
        if not run:
            raise ValueError("Run not found")
        if run["expires_at"] and time.time() >= run["expires_at"]:
            return self._transition(run_id, RunState.EXPIRED, "expired_before_approval", actor=actor)
        proposal = memory.get_proposal(self.store, run["proposal_id"])
        if not proposal or proposal.get("status") == "revoked":
            return self._transition(run_id, RunState.CANCELLED, "proposal_revoked", actor=actor)
        digest = compute_approval_digest(proposal)
        if digest != run["approval_digest"]:
            return self._transition(
                run_id, RunState.CANCELLED, "proposal_modified_since_creation", actor=actor
            )
        # Verify checkpoint has not changed since proposal was registered.
        cp_id = proposal.get("checkpoint_id")
        if cp_id and proposal.get("revision_digest"):
            cp = memory.get_checkpoint(self.store, cp_id)
            if not cp or not cp.get("latest_revision") or cp["latest_revision"]["digest"] != proposal["revision_digest"]:
                return self._transition(
                    run_id, RunState.CANCELLED, "checkpoint_changed_since_registration", actor=actor
                )
        with self.store.transaction():
            self.store.db.execute(
                "UPDATE continuation_proposals SET status='approved', approval_digest=?, updated_at=? WHERE id=?",
                (digest, stamp(), proposal["id"]),
            )
        return self._transition(
            run_id,
            RunState.APPROVED,
            "approved",
            extra={"approved_at": stamp(), "approved_by": actor, "approval_digest": digest},
            actor=actor,
        )

    def mark_waiting_for_jobs(self, run_id: int, actor: str = "system") -> dict[str, Any]:
        return self._transition(run_id, RunState.WAITING_FOR_CURRENT_JOBS, "jobs_active", actor=actor)

    def arm_after_power(
        self,
        run_id: int,
        power_action: str,
        *,
        test_mode: bool = False,
        actor: str = "system",
    ) -> dict[str, Any]:
        """Prepare a continuation to wait for the next boot after restart or shutdown."""
        if power_action not in ("restart", "shutdown"):
            raise ValueError(f"Unsupported power action for continuation: {power_action}")
        run = self.get_run(run_id)
        if not run:
            raise ValueError("Run not found")
        if self.store.get("autonomy_emergency_stop", False):
            return self._transition(run_id, RunState.CANCELLED, "emergency_stop", actor=actor)
        if test_mode:
            self.store.audit(
                actor,
                "arm_skipped_test_mode",
                "continuation_run",
                str(run_id),
                details={"power_action": power_action},
            )
            return self._transition(
                run_id, RunState.CANCELLED, "skipped_in_test_mode", actor=actor
            )
        global_cap = int(self.store.get("autonomy_max_restarts", 2))
        cap = min(int(run["max_restarts"]), global_cap)
        if run["restart_count"] >= cap:
            return self._transition(
                run_id,
                RunState.FAILED,
                f"restart_limit_reached ({run['restart_count']}/{cap})",
                actor=actor,
            )
        target_wait = (
            RunState.WAITING_FOR_RESTART if power_action == "restart" else RunState.WAITING_FOR_SHUTDOWN
        )
        current = RunState(run["state"])
        if current in (RunState.APPROVED, RunState.WAITING_FOR_CURRENT_JOBS):
            self._transition(run_id, target_wait, f"preparing_{power_action}", actor=actor)
        boot_before = str(restart.boot_id())
        return self._transition(
            run_id,
            RunState.WAITING_FOR_BOOT,
            f"awaiting_boot_after_{power_action}",
            extra={
                "boot_id_before": boot_before,
                "power_action": power_action,
                "restart_count": run["restart_count"] + 1,
            },
            actor=actor,
        )

    def mark_power_failed(self, run_id: int, reason: str = "power_request_failed") -> dict[str, Any]:
        run = self.get_run(run_id)
        if not run or RunState(run["state"]) in TERMINAL_STATES:
            return run
        return self._transition(run_id, RunState.FAILED, reason, actor="system")

    def invalidate_proposal_runs(self, proposal_id: int, reason: str = "command_modified") -> int:
        now = time.time()
        with self.store.transaction():
            cur = self.store.db.execute(
                """UPDATE continuation_runs
                   SET state='cancelled', state_reason=?, finished_at=COALESCE(finished_at, ?)
                   WHERE proposal_id=? AND state IN (
                       'created','waiting_for_approval','approved','waiting_for_current_jobs',
                       'waiting_for_shutdown','waiting_for_restart','waiting_for_boot',
                       'waiting_for_user_session','waiting_for_dependencies'
                   )""",
                (reason, now, int(proposal_id)),
            )
            return cur.rowcount

    def cancel_run(self, run_id: int, *, actor: str = "user", reason: str = "cancelled_by_user") -> dict[str, Any]:
        run = self.get_run(run_id)
        if not run:
            raise ValueError("Run not found")
        if RunState(run["state"]) in TERMINAL_STATES:
            return run
        if run["pid"] and run["state"] in (RunState.STARTING.value, RunState.RUNNING.value):
            try:
                proc = psutil.Process(int(run["pid"]))
                if run["pid_create_time"] is None or abs(proc.create_time() - run["pid_create_time"]) <= 1.0:
                    proc.terminate()
            except psutil.Error:
                pass
        return self._transition(run_id, RunState.CANCELLED, reason, actor=actor)

    def emergency_stop(self, *, actor: str = "user") -> int:
        """Immediately halt all autonomous scheduling and cancel non-terminal runs."""
        now = time.time()
        with self.store.transaction():
            self.store.db.execute(
                "INSERT OR REPLACE INTO state VALUES ('autonomy_emergency_stop', 'true')"
            )
            self.store.db.execute(
                "INSERT OR REPLACE INTO state VALUES ('autonomy_enabled', 'false')"
            )
            self.store.db.execute("DELETE FROM state WHERE key='restart_once'")
            placeholders = ",".join("?" for _ in ACTIVE_NON_TERMINAL_STATES)
            cur = self.store.db.execute(
                f"""UPDATE continuation_runs
                    SET state='cancelled', state_reason='emergency_stop',
                        finished_at=COALESCE(finished_at, ?)
                    WHERE state IN ({placeholders})""",
                (now, *ACTIVE_NON_TERMINAL_STATES),
            )
            cancelled = cur.rowcount
            self.store.db.execute(
                """UPDATE workflows
                   SET status='cancelled', finished_at=COALESCE(finished_at, ?), updated_at=?
                   WHERE status IN ('pending','running','paused','waiting_for_boot')""",
                (now, stamp()),
            )
        self.store.audit(
            actor,
            "emergency_stop",
            "system",
            "*",
            status="ok",
            details={"cancelled_runs": cancelled},
        )
        self._emit(
            "intervention_required",
            "DeskRelay — Emergency Stop",
            f"Emergency stop activated. Cancelled {cancelled} pending/active run(s).",
        )
        return cancelled

    def recover_interrupted(self) -> list[int]:
        """Detect crashed or unexpectedly interrupted runs without auto-replaying them."""
        interrupted_ids: list[int] = []
        rows = self.list_runs(states=[RunState.STARTING.value, RunState.RUNNING.value])
        for run in rows:
            alive = False
            if run["pid"]:
                try:
                    proc = psutil.Process(int(run["pid"]))
                    if proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE:
                        if (
                            run["pid_create_time"] is None
                            or abs(proc.create_time() - run["pid_create_time"]) <= 1.0
                        ):
                            alive = True
                except psutil.Error:
                    alive = False
            if not alive:
                self._transition(
                    run["id"],
                    RunState.INTERRUPTED,
                    "process_missing_after_crash_or_shutdown",
                    actor="recovery",
                )
                interrupted_ids.append(run["id"])
        return interrupted_ids

    def _boot_verified(self, run: dict[str, Any]) -> tuple[bool, str]:
        if not run.get("boot_id_before"):
            return True, ""
        current_boot = str(restart.boot_id())
        if current_boot == str(run["boot_id_before"]):
            return False, "same_boot"
        try:
            old_num = float(run["boot_id_before"])
            new_num = float(current_boot)
            if abs(new_num - old_num) < 2.0:
                return False, "same_boot"
        except ValueError:
            pass
        elapsed = psutil.boot_time() - float(run["requested_at"])
        window = restart.SHUTDOWN_WINDOW if run.get("power_action") == "shutdown" else restart.BOOT_WINDOW
        if not -1.0 <= elapsed <= window:
            return False, "boot_window_expired"
        return True, ""

    def process_post_boot(
        self,
        *,
        interactive_session: bool,
        desktop_available: bool,
        test_mode: bool,
        network_probe: Callable[[], bool] | None = None,
    ) -> list[tuple[dict[str, Any], subprocess.Popen | None]]:
        """Evaluate boot/waiting continuations and atomically claim & launch eligible ones."""
        self.recover_interrupted()
        if test_mode or self.store.get("autonomy_emergency_stop", False):
            return []
        if not self.store.get("autonomy_enabled", False):
            return []

        results: list[tuple[dict[str, Any], subprocess.Popen | None]] = []
        candidates = self.list_runs(
            states=[
                RunState.WAITING_FOR_BOOT.value,
                RunState.WAITING_FOR_USER_SESSION.value,
                RunState.WAITING_FOR_DEPENDENCIES.value,
            ]
        )
        for run in reversed(candidates):
            run_id = run["id"]
            if run["expires_at"] and time.time() >= run["expires_at"]:
                results.append(
                    (self._transition(run_id, RunState.EXPIRED, "run_expired"), None)
                )
                continue

            proposal = memory.get_proposal(self.store, run["proposal_id"])
            if not proposal or proposal.get("status") == "revoked":
                results.append(
                    (self._transition(run_id, RunState.CANCELLED, "proposal_revoked"), None)
                )
                continue

            # Verify command has not been tampered with since approval.
            if compute_approval_digest(proposal) != run["approval_digest"]:
                results.append(
                    (
                        self._transition(run_id, RunState.CANCELLED, "approval_digest_mismatch"),
                        None,
                    )
                )
                continue

            # Check boot verification when waiting for boot.
            if run["state"] == RunState.WAITING_FOR_BOOT.value:
                boot_ok, boot_reason = self._boot_verified(run)
                if not boot_ok:
                    if boot_reason == "same_boot":
                        # Still in the pre-reboot session — keep waiting safely.
                        continue
                    results.append(
                        (self._transition(run_id, RunState.EXPIRED, boot_reason), None)
                    )
                    continue

            mode = parse_mode(run["execution_mode"])
            if mode == ExecutionMode.MANUAL:
                updated = self._transition(
                    run_id, RunState.WAITING_FOR_APPROVAL, "manual_mode_requires_confirmation"
                )
                self._emit(
                    "intervention_required",
                    "DeskRelay",
                    f"Approval required to resume {proposal['agent_name']} ({proposal['session_id']}).",
                )
                results.append((updated, None))
                continue

            if mode == ExecutionMode.AUTOMATIC and not interactive_session:
                if run["state"] != RunState.WAITING_FOR_USER_SESSION.value:
                    updated = self._transition(
                        run_id,
                        RunState.WAITING_FOR_USER_SESSION,
                        "automatic_mode_awaits_user_login",
                    )
                    results.append((updated, None))
                continue

            # Run pre-flight checks.
            report = preflight.run_preflight(
                self.store,
                proposal,
                run,
                interactive_session=interactive_session,
                desktop_available=desktop_available,
                test_mode=test_mode,
                network_probe=network_probe,
            )
            if not report.ok:
                if report.waiting_state:
                    target = RunState(report.waiting_state)
                    updated = (
                        run
                        if run["state"] == target.value
                        else self._transition(
                            run_id,
                            target,
                            report.checks[-1].message if report.checks else "waiting",
                        )
                    )
                    if any(c.code == "auth_required" for c in report.checks):
                        self._emit(
                            "auth_required",
                            "DeskRelay",
                            f"Authentication required for {proposal['agent_name']}.",
                        )
                    results.append((updated, None))
                else:
                    updated = self._transition(
                        run_id, RunState.FAILED, report.failure_reason or "preflight_failed"
                    )
                    self._emit(
                        "task_failed",
                        "DeskRelay",
                        f"Continuation #{run_id} failed pre-flight: {report.failure_reason}",
                    )
                    results.append((updated, None))
                continue

            # Ensure state is WAITING_FOR_DEPENDENCIES before atomic claim.
            if run["state"] != RunState.WAITING_FOR_DEPENDENCIES.value:
                self._transition(run_id, RunState.WAITING_FOR_DEPENDENCIES, "preflight_started")

            # Durable atomic claim BEFORE launching subprocess to prevent double-execution.
            claimed = False
            with self.store.transaction():
                row = self.store.db.execute(
                    "SELECT state, claimed_at FROM continuation_runs WHERE id=?", (run_id,)
                ).fetchone()
                if row and row[0] == RunState.WAITING_FOR_DEPENDENCIES.value and row[1] is None:
                    self.store.db.execute(
                        "UPDATE continuation_runs SET state=?, state_reason='claimed_for_launch', claimed_at=? WHERE id=?",
                        (RunState.STARTING.value, time.time(), run_id),
                    )
                    claimed = True
            if not claimed:
                continue

            if proposal.get("grant_id") is not None:
                try:
                    permissions.consume_execution(
                        self.store, int(proposal["grant_id"]), restart=bool(run.get("boot_id_before"))
                    )
                except PermissionError as err:
                    updated = self._transition(run_id, RunState.FAILED, str(err))
                    results.append((updated, None))
                    continue

            try:
                child = self._spawn(run_id, proposal)
                proc_created = psutil.Process(child.pid).create_time()
                updated = self._transition(
                    run_id,
                    RunState.RUNNING,
                    "launched",
                    extra={
                        "pid": child.pid,
                        "pid_create_time": proc_created,
                        "started_at": time.time(),
                    },
                )
                with self.store.db:
                    self.store.db.execute(
                        "UPDATE continuation_proposals SET status='running', updated_at=? WHERE id=?",
                        (stamp(), proposal["id"]),
                    )
                log.info("continuation run=%d started pid=%d", run_id, child.pid)
                self._emit(
                    "session_resumed",
                    "DeskRelay",
                    f"AI session resumed: {proposal['agent_name']} ({proposal['session_id']}).",
                )
                results.append((updated, child))
            except Exception as error:
                failure("continuation launch", error)
                updated = self._transition(
                    run_id, RunState.FAILED, f"launch_error:{type(error).__name__}"
                )
                self._emit(
                    "task_failed",
                    "DeskRelay",
                    f"Failed to start continuation #{run_id} ({type(error).__name__}).",
                )
                results.append((updated, None))
        return results

    def _spawn(self, run_id: int, proposal: dict[str, Any]) -> subprocess.Popen:
        env = external_env()
        env["DESKRELAY_PROJECT"] = proposal["project_path"]
        env["DESKRELAY_RUN_ID"] = str(run_id)
        env["DESKRELAY_SESSION_ID"] = proposal["session_id"]
        if proposal.get("checkpoint_id") is not None:
            env["DESKRELAY_CONTEXT_ID"] = str(proposal["checkpoint_id"])
        if proposal.get("prompt"):
            env["DESKRELAY_CONTINUATION_PROMPT"] = proposal["prompt"]
        with external_program():
            return subprocess.Popen(
                list(proposal["argv"]),
                cwd=proposal["working_dir"],
                shell=False,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

    def poll_run(self, run_id: int, child: subprocess.Popen) -> dict[str, Any] | None:
        """Check running child exit code or timeout; finalize state & report."""
        run = self.get_run(run_id)
        if not run or RunState(run["state"]) in TERMINAL_STATES:
            return run
        code = child.poll()
        now = time.time()
        if code is None:
            started = run["started_at"] or now
            if now - started > float(run["timeout_sec"]):
                try:
                    child.terminate()
                    child.wait(timeout=5)
                except (OSError, subprocess.SubprocessError):
                    try:
                        child.kill()
                    except OSError:
                        pass
                code = -1
                reason = f"timeout_after_{run['timeout_sec']}s"
            else:
                return None
        else:
            reason = "completed" if code == 0 else f"exit_code_{code}"

        final_state = RunState.COMPLETED if code == 0 else RunState.FAILED
        proposal = memory.get_proposal(self.store, run["proposal_id"]) if run["proposal_id"] else {}
        report = {
            "run_id": run_id,
            "agent_name": proposal.get("agent_name", ""),
            "session_id": proposal.get("session_id", ""),
            "commands_executed": [redact_argv(proposal.get("argv", []))] if proposal else [],
            "exit_code": code,
            "duration_sec": round(now - float(run["started_at"] or now), 2),
            "restart_count": run["restart_count"],
            "final_state": final_state.value,
            "reason": reason,
        }
        updated = self._transition(
            run_id,
            final_state,
            reason,
            extra={
                "exit_code": code,
                "finished_at": now,
                "result_summary": reason,
                "report_json": json.dumps(report, ensure_ascii=False),
            },
        )
        if proposal.get("id"):
            with self.store.db:
                self.store.db.execute(
                    "UPDATE continuation_proposals SET status=?, updated_at=? WHERE id=?",
                    (final_state.value, stamp(), proposal["id"]),
                )
        event = "task_completed" if final_state == RunState.COMPLETED else "task_failed"
        self._emit(
            event,
            "DeskRelay",
            f"Continuation #{run_id} ({proposal.get('agent_name', 'agent')}) {final_state.value}.",
        )
        return updated
