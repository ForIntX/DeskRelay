"""Step-DAG autonomous workflow engine with parallel steps, conditions, retries and multi-restart recovery."""

from __future__ import annotations

import json
import subprocess
import time
from collections import deque
from pathlib import Path
from typing import Any

from ..core import memory
from ..core.autonomy import redact_argv, redact_text
from ..core.environment import external_env, external_program
from ..core.store import stamp
from ..diagnostics import failure, log
from .restart import command as resolve_command

MAX_STEPS = 64
STEP_TYPES = frozenset({"command", "ai_continuation", "power_action", "checkpoint_verify"})
CONDITION_TYPES = frozenset({"on_success", "on_failure", "always", "file_exists", "checkpoint_changed"})
TERMINAL_STEP_STATES = frozenset({"completed", "failed", "skipped", "cancelled"})


def validate_workflow_definition(defn: dict[str, Any], *, max_restarts: int = 2) -> dict[str, Any]:
    """Validate Step-DAG structure, cycle-freedom, recursion caps and step payloads."""
    if not isinstance(defn, dict):
        raise ValueError("Workflow definition must be a dictionary")
    steps = defn.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("Workflow must contain at least one step")
    if len(steps) > MAX_STEPS:
        raise ValueError(f"Workflow exceeds maximum step count ({MAX_STEPS})")

    seen_keys: dict[str, dict[str, Any]] = {}
    power_restarts = 0
    normalized_steps: list[dict[str, Any]] = []

    for idx, raw in enumerate(steps):
        if not isinstance(raw, dict):
            raise ValueError(f"Step {idx} must be a dictionary")
        key = str(raw.get("key") or raw.get("step_key") or f"step_{idx + 1}").strip()
        if not key or key in seen_keys:
            raise ValueError(f"Duplicate or invalid step key: {key!r}")
        step_type = str(raw.get("type") or raw.get("step_type") or "command").strip()
        if step_type not in STEP_TYPES:
            raise ValueError(f"Unsupported step type: {step_type!r}")
        title = str(raw.get("title") or key).strip()[:180]
        depends_on = raw.get("depends_on") or []
        if not isinstance(depends_on, list) or not all(isinstance(d, str) for d in depends_on):
            raise ValueError(f"depends_on for step {key!r} must be a list of step keys")

        cond = raw.get("condition") or {"type": "on_success"}
        if isinstance(cond, str):
            cond = {"type": cond}
        if not isinstance(cond, dict) or cond.get("type", "on_success") not in CONDITION_TYPES:
            raise ValueError(f"Invalid condition for step {key!r}")

        payload = raw.get("payload") or {}
        if not isinstance(payload, dict):
            raise ValueError(f"Payload for step {key!r} must be a dictionary")

        if step_type == "command":
            argv = payload.get("argv")
            cwd = payload.get("cwd") or defn.get("project_path") or ""
            if not isinstance(argv, list) or not argv:
                raise ValueError(f"Command step {key!r} requires non-empty argv")
            resolved = resolve_command(argv, cwd)
            payload = {"argv": resolved["argv"], "cwd": resolved["cwd"]}
        elif step_type == "power_action":
            action = str(payload.get("action") or "").strip().lower()
            if action not in ("notify", "lock", "sleep", "restart", "shutdown"):
                raise ValueError(f"Invalid power_action '{action}' in step {key!r}")
            if action in ("restart", "shutdown"):
                power_restarts += 1
        elif step_type == "checkpoint_verify":
            if "checkpoint_id" not in payload or "digest" not in payload:
                raise ValueError(f"checkpoint_verify step {key!r} requires checkpoint_id and digest")
        elif step_type == "ai_continuation":
            if "proposal_id" not in payload:
                raise ValueError(f"ai_continuation step {key!r} requires proposal_id")

        max_retries = max(0, min(5, int(raw.get("max_retries", 0))))
        timeout_sec = max(10, min(86400, int(raw.get("timeout_sec", 1800))))

        entry = {
            "key": key,
            "title": title,
            "type": step_type,
            "depends_on": list(dict.fromkeys(depends_on)),
            "condition": cond,
            "payload": payload,
            "max_retries": max_retries,
            "timeout_sec": timeout_sec,
        }
        seen_keys[key] = entry
        normalized_steps.append(entry)

    # Check all dependency references exist
    for step in normalized_steps:
        for dep in step["depends_on"]:
            if dep not in seen_keys:
                raise ValueError(f"Step {step['key']!r} depends on unknown step {dep!r}")
            if dep == step["key"]:
                raise ValueError(f"Step {step['key']!r} cannot depend on itself")

    # Kahn's topological sort to reject cycles and recursive workflows
    in_degree = {s["key"]: len(s["depends_on"]) for s in normalized_steps}
    children: dict[str, list[str]] = {s["key"]: [] for s in normalized_steps}
    for s in normalized_steps:
        for dep in s["depends_on"]:
            children[dep].append(s["key"])
    queue = deque(k for k, deg in in_degree.items() if deg == 0)
    visited = 0
    while queue:
        node = queue.popleft()
        visited += 1
        for child in children[node]:
            in_degree[child] -= 1
            if in_degree[child] == 0:
                queue.append(child)
    if visited != len(normalized_steps):
        raise ValueError("Workflow contains a cycle; recursive workflows are not allowed")

    if power_restarts > max(0, int(max_restarts)):
        raise ValueError(
            f"Workflow requests {power_restarts} restart/shutdown step(s), exceeding max_restarts ({max_restarts})"
        )

    return {
        "steps": normalized_steps,
        "on_failure_action": str(defn.get("on_failure_action") or "notify"),
    }


def _evaluate_condition(cond: dict[str, Any], dep_states: list[str], store) -> bool:
    ctype = cond.get("type", "on_success")
    if ctype == "always":
        return True
    if ctype == "on_success":
        return all(s == "completed" for s in dep_states)
    if ctype == "on_failure":
        return any(s == "failed" for s in dep_states)
    if ctype == "file_exists":
        target = cond.get("path")
        return bool(target and Path(target).exists())
    if ctype == "checkpoint_changed":
        cp_id = cond.get("checkpoint_id")
        old_digest = cond.get("digest")
        if cp_id is None or not old_digest:
            return False
        cp = memory.get_checkpoint(store, int(cp_id))
        return bool(cp and cp.get("latest_revision") and cp["latest_revision"]["digest"] != old_digest)
    return False


class WorkflowEngine:
    """Persistent DAG orchestrator for sequential, parallel, conditional and multi-restart workflows."""

    def __init__(self, store, lifecycle_manager, *, notifier=None):
        self.store = store
        self.lifecycle = lifecycle_manager
        self.notifier = notifier
        self._active_procs: dict[tuple[int, str], tuple[subprocess.Popen, float]] = {}

    def _emit(self, event: str, title: str, message: str):
        if self.notifier is not None:
            try:
                self.notifier.notify(event, title, message)
            except Exception:
                pass

    def create_workflow(
        self,
        name: str,
        project_path: str | Path,
        definition: dict[str, Any],
        *,
        execution_mode: str = "manual",
        grant_id: int | None = None,
        max_restarts: int = 2,
        max_retries: int = 2,
        timeout_sec: int = 7200,
        expires_in_sec: int = 86400,
    ) -> int:
        proj = str(Path(project_path).expanduser().resolve(strict=True))
        defn_with_proj = {**definition, "project_path": proj}
        normalized = validate_workflow_definition(defn_with_proj, max_restarts=max_restarts)
        now_s = stamp()
        expires_at = time.time() + max(60, int(expires_in_sec))
        with self.store.transaction():
            cur = self.store.db.execute(
                """INSERT INTO workflows(
                    name, project_path, status, execution_mode, grant_id,
                    max_restarts, restarts_used, max_retries, timeout_sec,
                    definition_json, created_at, updated_at, expires_at
                ) VALUES (?,?,?,?,?,?,0,?,?,?,?,?,?)""",
                (
                    str(name).strip()[:160],
                    proj,
                    "pending",
                    execution_mode,
                    grant_id,
                    max(0, int(max_restarts)),
                    max(0, int(max_retries)),
                    max(10, int(timeout_sec)),
                    json.dumps(normalized, ensure_ascii=False),
                    now_s,
                    now_s,
                    expires_at,
                ),
            )
            wf_id = cur.lastrowid
            for step in normalized["steps"]:
                self.store.db.execute(
                    """INSERT INTO workflow_steps(
                        workflow_id, step_key, title, step_type, depends_on_json,
                        condition_json, payload_json, state, max_retries, timeout_sec
                    ) VALUES (?,?,?,?,?,?,?,'pending',?,?)""",
                    (
                        wf_id,
                        step["key"],
                        step["title"],
                        step["type"],
                        json.dumps(step["depends_on"]),
                        json.dumps(step["condition"]),
                        json.dumps(step["payload"], ensure_ascii=False),
                        step["max_retries"],
                        step["timeout_sec"],
                    ),
                )
        self.store.audit("user", "workflow_created", "workflow", str(wf_id), details={"name": name})
        return wf_id

    def get_workflow(self, workflow_id: int) -> dict[str, Any] | None:
        row = self.store.db.execute(
            """SELECT id, name, project_path, status, execution_mode, grant_id,
                      max_restarts, restarts_used, max_retries, timeout_sec,
                      created_at, updated_at, started_at, finished_at, paused_at,
                      expires_at, report_json
               FROM workflows WHERE id=?""",
            (int(workflow_id),),
        ).fetchone()
        if not row:
            return None
        step_rows = self.store.db.execute(
            """SELECT id, step_key, title, step_type, depends_on_json, condition_json,
                      payload_json, state, attempts, max_retries, timeout_sec,
                      exit_code, started_at, finished_at, error_summary
               FROM workflow_steps WHERE workflow_id=? ORDER BY id ASC""",
            (int(workflow_id),),
        ).fetchall()
        steps = [
            {
                "id": sr[0],
                "key": sr[1],
                "title": sr[2],
                "type": sr[3],
                "depends_on": json.loads(sr[4]),
                "condition": json.loads(sr[5]),
                "payload": json.loads(sr[6]),
                "state": sr[7],
                "attempts": sr[8],
                "max_retries": sr[9],
                "timeout_sec": sr[10],
                "exit_code": sr[11],
                "started_at": sr[12],
                "finished_at": sr[13],
                "error_summary": sr[14],
            }
            for sr in step_rows
        ]
        try:
            report = json.loads(row[16]) if row[16] else {}
        except ValueError:
            report = {}
        return {
            "id": row[0],
            "name": row[1],
            "project_path": row[2],
            "status": row[3],
            "execution_mode": row[4],
            "grant_id": row[5],
            "max_restarts": row[6],
            "restarts_used": row[7],
            "max_retries": row[8],
            "timeout_sec": row[9],
            "created_at": row[10],
            "updated_at": row[11],
            "started_at": row[12],
            "finished_at": row[13],
            "paused_at": row[14],
            "expires_at": row[15],
            "report": report,
            "steps": steps,
        }

    def workflow_history(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.store.db.execute(
            "SELECT id FROM workflows ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [wf for (wid,) in rows if (wf := self.get_workflow(wid)) is not None]

    def start_workflow(self, workflow_id: int, *, test_mode: bool = False) -> dict[str, Any]:
        wf = self.get_workflow(workflow_id)
        if not wf:
            raise ValueError("Workflow not found")
        if wf["status"] not in ("pending", "paused"):
            raise ValueError(f"Workflow cannot be started from status {wf['status']}")
        now = time.time()
        with self.store.transaction():
            self.store.db.execute(
                """UPDATE workflows SET status='running', started_at=COALESCE(started_at, ?),
                   paused_at=NULL, updated_at=? WHERE id=?""",
                (now, stamp(), int(workflow_id)),
            )
        self._emit("workflow_started", "DeskRelay", f"Workflow '{wf['name']}' started.")
        self.store.audit(
            "user",
            "workflow_started",
            "workflow",
            str(workflow_id),
            details={"test_mode": test_mode},
        )
        return self.get_workflow(workflow_id)

    def pause_workflow(self, workflow_id: int) -> dict[str, Any]:
        with self.store.transaction():
            self.store.db.execute(
                "UPDATE workflows SET status='paused', paused_at=?, updated_at=? WHERE id=? AND status='running'",
                (time.time(), stamp(), int(workflow_id)),
            )
        return self.get_workflow(workflow_id)

    def resume_workflow(self, workflow_id: int) -> dict[str, Any]:
        with self.store.transaction():
            self.store.db.execute(
                "UPDATE workflows SET status='running', paused_at=NULL, updated_at=? WHERE id=? AND status IN ('paused','waiting_for_boot')",
                (stamp(), int(workflow_id)),
            )
        return self.get_workflow(workflow_id)

    def cancel_workflow(self, workflow_id: int) -> dict[str, Any]:
        now = time.time()
        for (wid, key), (proc, _started) in list(self._active_procs.items()):
            if wid == int(workflow_id):
                try:
                    proc.terminate()
                except OSError:
                    pass
                self._active_procs.pop((wid, key), None)
        with self.store.transaction():
            self.store.db.execute(
                "UPDATE workflow_steps SET state='cancelled', finished_at=COALESCE(finished_at, ?) WHERE workflow_id=? AND state IN ('pending','running')",
                (now, int(workflow_id)),
            )
            self.store.db.execute(
                "UPDATE workflows SET status='cancelled', finished_at=?, updated_at=? WHERE id=?",
                (now, stamp(), int(workflow_id)),
            )
        self.store.audit("user", "workflow_cancelled", "workflow", str(workflow_id))
        return self.get_workflow(workflow_id)

    def _update_step(self, step_id: int, **fields):
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.store.db:
            self.store.db.execute(
                f"UPDATE workflow_steps SET {cols} WHERE id=?", (*fields.values(), step_id)
            )

    def _build_report(self, wf: dict[str, Any], final_status: str) -> dict[str, Any]:
        completed = [s["key"] for s in wf["steps"] if s["state"] == "completed"]
        failed = [s["key"] for s in wf["steps"] if s["state"] == "failed"]
        commands = [
            redact_argv(s["payload"]["argv"])
            for s in wf["steps"]
            if s["type"] == "command" and s["payload"].get("argv")
        ]
        now = time.time()
        return {
            "workflow_id": wf["id"],
            "name": wf["name"],
            "final_status": final_status,
            "tasks_completed": completed,
            "tasks_failed": failed,
            "restart_count": wf["restarts_used"],
            "duration_sec": round(now - float(wf["started_at"] or now), 2),
            "commands_executed": commands,
            "remaining_issues": [
                {"step": s["key"], "error": redact_text(s["error_summary"])}
                for s in wf["steps"]
                if s["error_summary"]
            ],
        }

    def tick_active(
        self,
        *,
        desktop=None,
        interactive_session: bool = True,
        desktop_available: bool = True,
        test_mode: bool = False,
    ) -> list[dict[str, Any]]:
        rows = self.store.db.execute(
            "SELECT id FROM workflows WHERE status IN ('running','waiting_for_boot') ORDER BY id ASC"
        ).fetchall()
        results = []
        for (wid,) in rows:
            results.append(
                self.tick(
                    wid,
                    desktop=desktop,
                    interactive_session=interactive_session,
                    desktop_available=desktop_available,
                    test_mode=test_mode,
                )
            )
        return results

    def tick(
        self,
        workflow_id: int,
        *,
        desktop=None,
        interactive_session: bool = True,
        desktop_available: bool = True,
        test_mode: bool = False,
    ) -> dict[str, Any]:
        wf = self.get_workflow(workflow_id)
        if not wf:
            raise ValueError("Workflow not found")
        if wf["status"] not in ("running", "waiting_for_boot"):
            return wf
        if self.store.get("autonomy_emergency_stop", False):
            return self.cancel_workflow(workflow_id)
        if wf["expires_at"] and time.time() >= wf["expires_at"]:
            with self.store.db:
                self.store.db.execute(
                    "UPDATE workflows SET status='expired', finished_at=?, updated_at=? WHERE id=?",
                    (time.time(), stamp(), workflow_id),
                )
            return self.get_workflow(workflow_id)

        # Resume workflow after a reboot if waiting_for_boot
        if wf["status"] == "waiting_for_boot":
            self.resume_workflow(workflow_id)
            wf = self.get_workflow(workflow_id)

        now = time.time()
        by_key = {s["key"]: s for s in wf["steps"]}

        # 1. Poll active command subprocesses
        for step in wf["steps"]:
            if step["state"] != "running" or step["type"] != "command":
                continue
            handle = self._active_procs.get((workflow_id, step["key"]))
            if handle is None:
                # Process missing (crash/restart)
                self._update_step(
                    step["id"],
                    state="failed",
                    finished_at=now,
                    error_summary="Process handle lost (interrupted).",
                )
                continue
            proc, started = handle
            code = proc.poll()
            if code is None:
                if now - started > float(step["timeout_sec"]):
                    try:
                        proc.terminate()
                        proc.wait(timeout=3)
                    except (OSError, subprocess.SubprocessError):
                        proc.kill()
                    code = -1
                    err = f"Timed out after {step['timeout_sec']}s"
                else:
                    continue
            else:
                err = "" if code == 0 else f"Exited with code {code}"
            self._active_procs.pop((workflow_id, step["key"]), None)
            if code == 0:
                self._update_step(step["id"], state="completed", exit_code=0, finished_at=now, error_summary="")
                self._emit("task_completed", "DeskRelay", f"Step '{step['title']}' completed.")
            elif step["attempts"] <= step["max_retries"]:
                # Allow limited retry
                self._update_step(step["id"], state="pending", exit_code=code, error_summary=err)
            else:
                self._update_step(step["id"], state="failed", exit_code=code, finished_at=now, error_summary=err)
                self._emit("task_failed", "DeskRelay", f"Step '{step['title']}' failed: {err}")

        # Reload steps after polling
        wf = self.get_workflow(workflow_id)
        by_key = {s["key"]: s for s in wf["steps"]}

        # 2. Evaluate pending steps whose dependencies are all terminal
        for step in wf["steps"]:
            if step["state"] != "pending":
                continue
            dep_states = [by_key[d]["state"] for d in step["depends_on"]]
            if any(st not in TERMINAL_STEP_STATES for st in dep_states):
                continue
            if not _evaluate_condition(step["condition"], dep_states, self.store):
                self._update_step(step["id"], state="skipped", finished_at=now)
                continue

            stype = step["type"]
            if stype == "command":
                argv = step["payload"]["argv"]
                cwd = step["payload"]["cwd"]
                try:
                    with external_program():
                        proc = subprocess.Popen(
                            list(argv),
                            cwd=cwd,
                            shell=False,
                            env=external_env(),
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                    self._active_procs[(workflow_id, step["key"])] = (proc, now)
                    self._update_step(
                        step["id"],
                        state="running",
                        attempts=step["attempts"] + 1,
                        started_at=now,
                    )
                except (OSError, subprocess.SubprocessError) as error:
                    failure("workflow command step", error)
                    self._update_step(
                        step["id"],
                        state="failed",
                        attempts=step["attempts"] + 1,
                        finished_at=now,
                        error_summary=type(error).__name__,
                    )
            elif stype == "checkpoint_verify":
                ok = memory.verify(
                    self.store, int(step["payload"]["checkpoint_id"]), str(step["payload"]["digest"])
                )
                self._update_step(
                    step["id"],
                    state="completed" if ok else "failed",
                    attempts=step["attempts"] + 1,
                    started_at=now,
                    finished_at=now,
                    error_summary="" if ok else "Checkpoint verification failed",
                )
            elif stype == "power_action":
                action = step["payload"]["action"]
                if test_mode:
                    self._update_step(
                        step["id"],
                        state="skipped",
                        started_at=now,
                        finished_at=now,
                        error_summary="Skipped in Test Mode",
                    )
                    continue
                if action in ("restart", "shutdown"):
                    if wf["restarts_used"] >= wf["max_restarts"]:
                        self._update_step(
                            step["id"],
                            state="failed",
                            started_at=now,
                            finished_at=now,
                            error_summary="Workflow max_restarts reached",
                        )
                        continue
                    with self.store.transaction():
                        self.store.db.execute(
                            "UPDATE workflows SET restarts_used=restarts_used+1, status='waiting_for_boot', updated_at=? WHERE id=?",
                            (stamp(), workflow_id),
                        )
                    self._update_step(
                        step["id"],
                        state="completed",
                        attempts=step["attempts"] + 1,
                        started_at=now,
                        finished_at=now,
                    )
                    self._emit(
                        "restart_requested" if action == "restart" else "shutdown_requested",
                        "DeskRelay",
                        f"Workflow '{wf['name']}' requested {action}.",
                    )
                    if desktop is not None:
                        try:
                            desktop.power(action)
                        except Exception as error:
                            failure("workflow power action", error)
                            self._update_step(
                                step["id"], state="failed", error_summary=type(error).__name__
                            )
                            with self.store.db:
                                self.store.db.execute(
                                    "UPDATE workflows SET status='failed', finished_at=?, updated_at=? WHERE id=?",
                                    (time.time(), stamp(), workflow_id),
                                )
                    return self.get_workflow(workflow_id)
                else:
                    if desktop is not None and action != "notify":
                        desktop.power(action)
                    self._update_step(
                        step["id"],
                        state="completed",
                        attempts=step["attempts"] + 1,
                        started_at=now,
                        finished_at=now,
                    )
            elif stype == "ai_continuation":
                prop_id = int(step["payload"]["proposal_id"])
                run = self.lifecycle.create_run(
                    prop_id,
                    execution_mode=wf["execution_mode"],
                    workflow_id=workflow_id,
                    workflow_step_id=step["id"],
                    auto_approve=(wf["execution_mode"] != "manual"),
                    actor="workflow",
                )
                self._update_step(
                    step["id"],
                    state="completed" if run["state"] == "approved" else "waiting_for_approval",
                    attempts=step["attempts"] + 1,
                    started_at=now,
                )

        # 3. Check workflow completion
        wf = self.get_workflow(workflow_id)
        if all(s["state"] in TERMINAL_STEP_STATES for s in wf["steps"]):
            has_failure = any(s["state"] == "failed" for s in wf["steps"])
            final_status = "failed" if has_failure else "completed"
            report = self._build_report(wf, final_status)
            with self.store.transaction():
                self.store.db.execute(
                    "UPDATE workflows SET status=?, finished_at=?, updated_at=?, report_json=? WHERE id=?",
                    (final_status, time.time(), stamp(), json.dumps(report, ensure_ascii=False), workflow_id),
                )
            log.info("workflow id=%d finished status=%s", workflow_id, final_status)
            self._emit(
                "workflow_completed" if not has_failure else "task_failed",
                "DeskRelay",
                f"Workflow '{wf['name']}' {final_status}.",
            )
        return self.get_workflow(workflow_id)
