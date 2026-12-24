"""Pre-flight dependency, environment, permission and duplicate-instance checks."""

from __future__ import annotations

import os
import socket
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from ..core.autonomy import redact_text
from ..core.environment import external_env
from . import permissions


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str  # "ok" | "wait" | "fail"
    message: str
    code: str = ""


@dataclass(frozen=True)
class PreflightReport:
    ok: bool
    waiting_state: str | None = None
    failure_reason: str = ""
    checks: tuple[CheckResult, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "waiting_state": self.waiting_state,
            "failure_reason": self.failure_reason,
            "checks": [
                {"name": c.name, "status": c.status, "message": redact_text(c.message), "code": c.code}
                for c in self.checks
            ],
        }


def default_network_probe(host: str = "1.1.1.1", port: int = 443, timeout: float = 2.0) -> bool:
    """Lightweight TCP reachability check without HTTP payloads or credentials."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _is_pid_alive(pid: int | None, create_time: float | None) -> bool:
    if not pid:
        return False
    try:
        proc = psutil.Process(int(pid))
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            return False
        if create_time is not None and abs(proc.create_time() - float(create_time)) > 1.0:
            return False
        return True
    except (psutil.Error, ValueError, OSError):
        return False


def run_preflight(
    store,
    proposal: dict,
    run: dict | None = None,
    *,
    interactive_session: bool = True,
    desktop_available: bool = True,
    test_mode: bool = False,
    network_probe: Callable[[], bool] | None = None,
    require_autonomy_enabled: bool = True,
) -> PreflightReport:
    """Verify environment, permissions, checkpoint integrity and duplicate-launch guards."""
    checks: list[CheckResult] = []
    waiting_state: str | None = None
    failure_reason = ""

    def wait(name: str, state: str, message: str, code: str = ""):
        nonlocal waiting_state
        checks.append(CheckResult(name, "wait", message, code))
        if waiting_state is None:
            waiting_state = state

    def fail(name: str, message: str, code: str = ""):
        nonlocal failure_reason
        checks.append(CheckResult(name, "fail", message, code))
        if not failure_reason:
            failure_reason = message

    def ok(name: str, message: str = "OK"):
        checks.append(CheckResult(name, "ok", message))

    # 1. Kill switch & Test Mode isolation
    if store.get("autonomy_emergency_stop", False):
        fail("emergency_stop", "Emergency stop is active.", "emergency_stop")
    elif require_autonomy_enabled and not store.get("autonomy_enabled", False):
        fail("autonomy_enabled", "Autonomous execution is disabled.", "autonomy_disabled")
    else:
        ok("autonomy_enabled", "Autonomous execution enabled.")

    if test_mode:
        fail("test_mode", "Test Mode prevents real autonomous continuation execution.", "test_mode")
    else:
        ok("test_mode", "Real execution mode active.")

    # 2. Grant validity (when linked to a grant)
    grant_id = proposal.get("grant_id")
    if grant_id is not None:
        grant = permissions.get_grant(store, int(grant_id))
        if not grant or grant.is_revoked:
            fail("grant", "Associated AI permission grant has been revoked.", "grant_revoked")
        elif grant.is_expired:
            fail("grant", "Associated AI permission grant has expired.", "grant_expired")
        elif grant.executions_used >= grant.max_executions:
            fail("grant", "Associated AI permission grant execution limit reached.", "grant_limit")
        else:
            ok("grant", f"Grant #{grant.id} active ({grant.permission_level.value}).")

    # 3. Checkpoint revision integrity
    cp_id = proposal.get("checkpoint_id")
    expected_digest = proposal.get("revision_digest") or ""
    if cp_id is not None and expected_digest:
        from ..core import memory

        cp = memory.get_checkpoint(store, int(cp_id))
        if not cp or not cp.get("latest_revision"):
            fail("checkpoint", "Bound checkpoint no longer exists.", "checkpoint_missing")
        elif cp["latest_revision"]["digest"] != expected_digest:
            fail(
                "checkpoint",
                "Checkpoint has changed since this continuation was registered or approved.",
                "checkpoint_changed",
            )
        else:
            ok("checkpoint", f"Checkpoint #{cp_id} digest verified.")

    # 4. Project & working directory availability
    project_path = Path(proposal.get("project_path") or "")
    working_dir = Path(proposal.get("working_dir") or "")
    try:
        if not project_path.is_absolute() or not project_path.is_dir():
            fail("project_dir", f"Project directory is unavailable: {project_path}", "missing_project")
        elif not os.access(project_path, os.R_OK | os.X_OK):
            wait(
                "project_dir",
                "waiting_for_user_session",
                "Project directory is not accessible yet (possibly encrypted or locked).",
                "project_inaccessible",
            )
        else:
            ok("project_dir", "Project directory accessible.")
    except OSError:
        wait(
            "project_dir",
            "waiting_for_user_session",
            "Project directory cannot be accessed yet.",
            "project_inaccessible",
        )

    try:
        if not working_dir.is_absolute() or not working_dir.is_dir():
            fail("working_dir", f"Working directory is unavailable: {working_dir}", "missing_cwd")
        elif not os.access(working_dir, os.R_OK | os.X_OK):
            wait(
                "working_dir",
                "waiting_for_user_session",
                "Working directory is not accessible yet.",
                "cwd_inaccessible",
            )
        else:
            ok("working_dir", "Working directory accessible.")
    except OSError:
        wait(
            "working_dir",
            "waiting_for_user_session",
            "Working directory cannot be accessed yet.",
            "cwd_inaccessible",
        )

    # 5. Executable availability
    exe_str = proposal.get("executable") or ""
    exe_path = Path(exe_str) if exe_str else None
    if (
        not exe_path
        or not exe_path.is_absolute()
        or not exe_path.is_file()
        or not os.access(exe_path, os.X_OK)
        or (os.name == "nt" and exe_path.suffix.lower() != ".exe")
    ):
        fail("executable", f"Executable is missing or not runnable: {exe_str}", "missing_executable")
    else:
        ok("executable", "Executable available.")

    # 6. Required files
    missing_files = []
    for raw_file in proposal.get("required_files") or []:
        candidate = Path(raw_file)
        if not candidate.is_absolute():
            candidate = working_dir / candidate
        if not candidate.exists():
            missing_files.append(str(raw_file))
    if missing_files:
        wait(
            "required_files",
            "waiting_for_dependencies",
            f"Required file(s) missing: {', '.join(missing_files)}",
            "missing_files",
        )
    elif proposal.get("required_files"):
        ok("required_files", "All required files exist.")

    # 7. Required environment variable names (values are NEVER logged or exposed)
    env = external_env()
    missing_env = [name for name in (proposal.get("required_env") or []) if not env.get(name)]
    if missing_env:
        wait(
            "required_env",
            "waiting_for_dependencies",
            f"Required environment variable(s) not set: {', '.join(missing_env)}",
            "missing_env",
        )
    elif proposal.get("required_env"):
        ok("required_env", "All required environment variables are present.")

    # 8. Interactive desktop requirement
    if proposal.get("requires_desktop"):
        if not (interactive_session and desktop_available):
            wait(
                "desktop",
                "waiting_for_user_session",
                "Interactive desktop session is required before launching this tool.",
                "desktop_required",
            )
        else:
            ok("desktop", "Interactive desktop session available.")

    # 9. Network availability
    if proposal.get("requires_network"):
        probe = network_probe or default_network_probe
        if not probe():
            wait(
                "network",
                "waiting_for_dependencies",
                "Network connection is required and currently unavailable.",
                "network_unavailable",
            )
        else:
            ok("network", "Network connection available.")

    # 10. Optional AI authentication check command
    auth_argv = proposal.get("auth_check_argv")
    if auth_argv and not failure_reason:
        try:
            proc = subprocess.run(
                list(auth_argv),
                cwd=str(working_dir) if working_dir.is_dir() else None,
                env=env,
                shell=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0:
                wait(
                    "auth",
                    "waiting_for_dependencies",
                    "AI agent authentication check failed. Sign in to the AI tool and retry.",
                    "auth_required",
                )
            else:
                ok("auth", "AI authentication verified.")
        except (OSError, subprocess.SubprocessError):
            wait(
                "auth",
                "waiting_for_dependencies",
                "AI agent authentication check could not be completed.",
                "auth_required",
            )

    # 11. Duplicate / already-running instance check
    current_run_id = run.get("id") if isinstance(run, dict) else None
    proposal_id = proposal.get("id")
    if proposal_id is not None:
        rows = store.db.execute(
            """SELECT id, pid, pid_create_time FROM continuation_runs
               WHERE proposal_id=? AND state IN ('starting','running')""",
            (int(proposal_id),),
        ).fetchall()
        for other_id, pid, created in rows:
            if current_run_id is not None and other_id == current_run_id:
                continue
            if _is_pid_alive(pid, created):
                fail(
                    "duplicate",
                    f"Continuation is already running (run #{other_id}, PID {pid}).",
                    "already_running",
                )
                break
        else:
            ok("duplicate", "No duplicate running instance detected.")

    is_ok = not failure_reason and waiting_state is None
    return PreflightReport(
        ok=is_ok,
        waiting_state=None if failure_reason else waiting_state,
        failure_reason=failure_reason,
        checks=tuple(checks),
    )
