"""Zero-dependency local stdio MCP server (JSON-RPC 2.0) for DeskRelay.

Exposes 10 scoped tools reusing DeskRelay's services and permission engine.
Never exposes unrestricted shell execution, network listeners, or grant mutation.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from .. import diagnostics
from ..build_info import BUILD_ID, VERSION
from ..core import memory
from ..core.autonomy import format_command_parts
from ..core.store import Store
from ..platforms.background import background_manager
from . import permissions
from .lifecycle import ContinuationManager
from .notifications import build_execution_report
from .workflows import WorkflowEngine

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "read_project_context",
        "description": "Read the latest structured AI checkpoint for a project directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string"},
                "checkpoint_id": {"type": "integer"},
            },
        },
    },
    {
        "name": "save_project_context",
        "description": "Save a new structured project checkpoint revision (data only, never commands).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string"},
                "project_name": {"type": "string"},
                "agent_name": {"type": "string"},
                "session_id": {"type": "string"},
                "objective": {"type": "string"},
                "current": {"type": "string"},
                "next_action": {"type": "string"},
                "completed_tasks": {"type": "array", "items": {"type": "string"}},
                "remaining_tasks": {"type": "array", "items": {"type": "string"}},
                "execution_state": {"type": "string"},
                "decisions": {"type": "string"},
                "known_problems": {"type": "string"},
                "failed_attempts": {"type": "string"},
                "test_results": {"type": "string"},
                "modified_files": {"type": "array", "items": {"type": "string"}},
                "dependencies": {"type": "array", "items": {"type": "string"}},
                "issues": {"type": "string"},
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "list_checkpoints",
        "description": "List saved checkpoints and optionally filter by project path.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
        },
    },
    {
        "name": "update_task_progress",
        "description": "Append a new revision updating completed/remaining tasks, test results, and state.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "checkpoint_id": {"type": "integer"},
                "completed_tasks": {"type": "array", "items": {"type": "string"}},
                "remaining_tasks": {"type": "array", "items": {"type": "string"}},
                "execution_state": {"type": "string"},
                "test_results": {"type": "string"},
                "modified_files": {"type": "array", "items": {"type": "string"}},
                "next_action": {"type": "string"},
                "known_problems": {"type": "string"},
                "issues": {"type": "string"},
            },
            "required": ["checkpoint_id"],
        },
    },
    {
        "name": "read_workflow_status",
        "description": "Read workflow, step, and continuation run status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workflow_id": {"type": "integer"},
                "run_id": {"type": "integer"},
                "limit": {"type": "integer"},
            },
        },
    },
    {
        "name": "register_continuation_proposal",
        "description": "Register an explicit agent-owned session continuation command separately from checkpoint notes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "checkpoint_id": {"type": "integer"},
                "agent_name": {"type": "string"},
                "session_id": {"type": "string"},
                "argv": {"type": "array", "items": {"type": "string"}},
                "executable": {"type": "string"},
                "args": {"type": "array", "items": {"type": "string"}},
                "project_dir": {"type": "string"},
                "working_dir": {"type": "string"},
                "continuation_prompt": {"type": "string"},
                "required_env": {"type": "array", "items": {"type": "string"}},
                "required_files": {"type": "array", "items": {"type": "string"}},
                "requires_desktop": {"type": "boolean"},
                "requires_network": {"type": "boolean"},
                "expected_completion": {"type": "string"},
                "progress_summary": {"type": "string"},
                "remaining_tasks": {"type": "array", "items": {"type": "string"}},
                "timeout_sec": {"type": "integer"},
            },
            "required": ["checkpoint_id", "agent_name", "session_id", "project_dir"],
        },
    },
    {
        "name": "request_authorized_action",
        "description": "Request scheduling of a registered continuation proposal or workflow action (enforces user approval & limits).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "proposal_id": {"type": "integer"},
                "power_action": {
                    "type": "string",
                    "enum": ["", "notify", "lock", "sleep", "restart", "shutdown"],
                },
                "ttl_sec": {"type": "integer"},
            },
            "required": ["proposal_id"],
        },
    },
    {
        "name": "report_execution_result",
        "description": "Save a structured result report for a continuation run or workflow.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "integer"},
                "summary": {"type": "string"},
                "status": {"type": "string", "enum": ["completed", "failed"]},
                "test_results": {"type": "string"},
            },
            "required": ["run_id", "summary"],
        },
    },
    {
        "name": "cancel_pending_tasks",
        "description": "Cancel pending continuation runs or workflows within the caller's authorized scope.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "integer"},
                "workflow_id": {"type": "integer"},
                "reason": {"type": "string"},
            },
        },
    },
    {
        "name": "read_diagnostics",
        "description": "Read approved, redacted DeskRelay diagnostic status and recent audit entries.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
        },
    },
]


class DeskRelayMCP:
    """Handle MCP JSON-RPC requests against a Store and optional agent grant token."""

    def __init__(self, store: Store, agent_token: str | None = None):
        self.store = store
        self.raw_token = agent_token
        self.manager = ContinuationManager(store)
        self.workflows = WorkflowEngine(store, self.manager)

    def _current_grant(self):
        return permissions.authenticate(self.store, self.raw_token)

    def _require_auth(
        self,
        action: str,
        *,
        project_path: str | None = None,
        executable: str | None = None,
        workflow_id: int | None = None,
        power_action: str | None = None,
        needs_restart: bool = False,
    ):
        grant = self._current_grant()
        decision = permissions.authorize(
            self.store,
            grant,
            action,
            project_path=project_path,
            executable=executable,
            workflow_id=workflow_id,
            power_action=power_action,
            needs_restart=needs_restart,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        return grant, decision

    def call_tool(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        params = args or {}
        if name == "read_project_context":
            proj = params.get("project_path")
            cp_id = params.get("checkpoint_id")
            if cp_id is not None:
                cp = memory.get_checkpoint(self.store, int(cp_id))
                if not cp:
                    return {"found": False}
                self._require_auth("read_context", project_path=cp["project_path"])
                return {"found": True, "checkpoint": cp}
            self._require_auth("read_context", project_path=proj)
            items = memory.list_checkpoints(self.store, proj, limit=1)
            return {"found": bool(items), "checkpoint": items[0] if items else None}

        if name == "save_project_context":
            proj = str(params.get("project_path") or "")
            self._require_auth("save_context", project_path=proj)
            saved = memory.save_v2(self.store, params)
            return {"saved": True, **saved}

        if name == "list_checkpoints":
            proj = params.get("project_path")
            self._require_auth("list_checkpoints", project_path=proj)
            limit = max(1, min(100, int(params.get("limit", 25))))
            return {"checkpoints": memory.list_checkpoints(self.store, proj, limit=limit)}

        if name == "update_task_progress":
            cp_id = int(params["checkpoint_id"])
            cp = memory.get_checkpoint(self.store, cp_id)
            if not cp or not cp.get("latest_revision"):
                raise ValueError("Checkpoint not found")
            self._require_auth("update_progress", project_path=cp["project_path"])
            rev = cp["latest_revision"]
            merged = {
                "project_path": cp["project_path"],
                "project_name": cp["project_name"],
                "agent_name": cp["agent_name"],
                "session_id": cp["session_id"],
                "objective": rev["objective"],
                "current": rev["current"],
                "next_action": params.get("next_action") or rev["next_action"],
                "execution_state": params.get("execution_state") or rev["execution_state"],
                "completed_tasks": params.get("completed_tasks", rev["completed_tasks"]),
                "remaining_tasks": params.get("remaining_tasks", rev["remaining_tasks"]),
                "modified_files": params.get("modified_files", rev["modified_files"]),
                "dependencies": rev["dependencies"],
                "decisions": rev["decisions"],
                "known_problems": params.get("known_problems", rev["known_problems"]),
                "failed_attempts": rev["failed_attempts"],
                "test_results": params.get("test_results", rev["test_results"]),
                "issues": params.get("issues", rev["issues"]),
                "done": rev["done"],
            }
            saved = memory.save_v2(self.store, merged, checkpoint_id=cp_id)
            return {"updated": True, **saved}

        if name == "read_workflow_status":
            wf_id = params.get("workflow_id")
            run_id = params.get("run_id")
            self._require_auth("read_workflow", workflow_id=int(wf_id) if wf_id is not None else None)
            if run_id is not None:
                run = self.manager.get_run(int(run_id))
                return {"run": run, "report": build_execution_report(self.store, run_id=int(run_id)) if run else None}
            if wf_id is not None:
                wf = self.workflows.get_workflow(int(wf_id))
                return {"workflow": wf, "report": build_execution_report(self.store, workflow_id=int(wf_id)) if wf else None}
            limit = max(1, min(50, int(params.get("limit", 10))))
            return {
                "workflows": self.workflows.workflow_history(limit=limit),
                "runs": self.manager.list_runs(limit=limit),
            }

        if name == "register_continuation_proposal":
            proj = str(params.get("project_dir") or "")
            cp_id = int(params["checkpoint_id"])
            cp = memory.get_checkpoint(self.store, cp_id)
            if not cp:
                raise ValueError("Checkpoint not found")
            exe = None
            if params.get("argv"):
                exe = str(params["argv"][0])
            elif params.get("executable"):
                exe = str(params["executable"])
            grant, _decision = self._require_auth(
                "register_proposal", project_path=proj, executable=exe
            )
            prop_id = memory.attach_proposal(
                self.store, cp_id, params, grant_id=grant.id if grant else None
            )
            prop = memory.get_proposal(self.store, prop_id)
            return {
                "proposal_id": prop_id,
                "status": prop["status"],
                "command_summary": format_command_parts(prop),
            }

        if name == "request_authorized_action":
            prop_id = int(params["proposal_id"])
            prop = memory.get_proposal(self.store, prop_id)
            if not prop:
                raise ValueError("Proposal not found")
            power_action = str(params.get("power_action") or "").strip().lower()
            grant, decision = self._require_auth(
                "request_action",
                project_path=prop["project_path"],
                executable=prop["executable"],
                power_action=power_action or None,
                needs_restart=power_action in ("restart", "shutdown"),
            )
            auto_approve = (
                grant is not None
                and not decision.requires_approval
                and self.store.get("autonomy_mode", "manual") != "manual"
            )
            run = self.manager.create_run(
                prop_id,
                power_action=power_action,
                ttl_sec=int(params.get("ttl_sec", 86400)),
                auto_approve=auto_approve,
                actor=grant.agent_name if grant else "unauthenticated",
            )
            return {
                "run_id": run["id"],
                "state": run["state"],
                "requires_approval": run["state"] == "waiting_for_approval",
            }

        if name == "report_execution_result":
            run_id = int(params["run_id"])
            run = self.manager.get_run(run_id)
            if not run:
                raise ValueError("Run not found")
            prop = memory.get_proposal(self.store, run["proposal_id"]) if run["proposal_id"] else {}
            self._require_auth("report_result", project_path=prop.get("project_path"))
            summary = str(params.get("summary") or "")[:2000]
            with self.store.db:
                self.store.db.execute(
                    "UPDATE continuation_runs SET result_summary=? WHERE id=?",
                    (summary, run_id),
                )
            self.store.audit(
                "agent",
                "result_reported",
                "continuation_run",
                str(run_id),
                details={"status": params.get("status", ""), "summary": summary[:200]},
            )
            return {"recorded": True, "run_id": run_id}

        if name == "cancel_pending_tasks":
            run_id = params.get("run_id")
            wf_id = params.get("workflow_id")
            reason = str(params.get("reason") or "cancelled_by_agent")[:200]
            if run_id is not None:
                run = self.manager.get_run(int(run_id))
                if not run:
                    raise ValueError("Run not found")
                prop = memory.get_proposal(self.store, run["proposal_id"]) if run["proposal_id"] else {}
                grant, _ = self._require_auth("cancel_pending", project_path=prop.get("project_path"))
                updated = self.manager.cancel_run(
                    int(run_id), actor=grant.agent_name if grant else "agent", reason=reason
                )
                return {"cancelled": True, "run_id": updated["id"], "state": updated["state"]}
            if wf_id is not None:
                wf = self.workflows.get_workflow(int(wf_id))
                if not wf:
                    raise ValueError("Workflow not found")
                self._require_auth("cancel_pending", project_path=wf["project_path"], workflow_id=int(wf_id))
                updated = self.workflows.cancel_workflow(int(wf_id))
                return {"cancelled": True, "workflow_id": updated["id"], "status": updated["status"]}
            raise ValueError("Specify run_id or workflow_id")

        if name == "read_diagnostics":
            self._require_auth("read_diagnostics")
            limit = max(1, min(100, int(params.get("limit", 30))))
            ok, integrity = self.store.check_integrity()
            return {
                "package": BUILD_ID,
                "autonomy_enabled": bool(self.store.get("autonomy_enabled", False)),
                "autonomy_mode": self.store.get("autonomy_mode", "manual"),
                "emergency_stop": bool(self.store.get("autonomy_emergency_stop", False)),
                "test_mode": bool(self.store.get("test_mode", True)),
                "db_integrity": {"ok": ok, "detail": integrity},
                "background": background_manager().status().to_dict(),
                "recent_audit": self.store.audit_entries(limit=limit),
                "recent_logs": diagnostics.recent_summary(limit=limit),
            }

        raise ValueError(f"Unknown MCP tool: {name}")

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        req_id = msg.get("id")
        if method == "notifications/initialized" or req_id is None:
            return None
        try:
            if method == "initialize":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "DeskRelay", "version": f"{VERSION}-pkg{BUILD_ID}"},
                    },
                }
            if method == "ping":
                return {"jsonrpc": "2.0", "id": req_id, "result": {}}
            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
            if method == "tools/call":
                params = msg.get("params") or {}
                tool_name = str(params.get("name") or "")
                tool_args = params.get("arguments") or {}
                result = self.call_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps(result, ensure_ascii=False)}
                        ],
                        "isError": False,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except PermissionError as err:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(err)})}],
                    "isError": True,
                },
            }
        except (ValueError, KeyError, TypeError, OSError) as err:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(err)})}],
                    "isError": True,
                },
            }


def serve_stdio(root: Path, *, stdin=None, stdout=None) -> int:
    """Serve MCP over stdio supporting newline-delimited JSON-RPC framing."""
    inp = stdin if stdin is not None else sys.stdin.buffer
    out = stdout if stdout is not None else sys.stdout.buffer
    token = os.environ.pop("DESKRELAY_AGENT_TOKEN", None)
    store = Store(root)
    server = DeskRelayMCP(store, agent_token=token)
    try:
        while True:
            line = inp.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped:
                continue
            framed = False
            if stripped.lower().startswith(b"content-length:"):
                framed = True
                length = int(stripped.split(b":", 1)[1].strip())
                while True:
                    hdr = inp.readline()
                    if not hdr or not hdr.strip():
                        break
                body = inp.read(length)
                if not body:
                    break
            else:
                body = stripped
            try:
                msg = json.loads(body.decode("utf-8"))
            except ValueError:
                continue
            response = server.handle_message(msg)
            if response is not None:
                encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
                if framed:
                    out.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
                else:
                    out.write(encoded + b"\n")
                out.flush()
        return 0
    finally:
        store.db.close()
