"""CLI fallback (`DeskRelay --autonomy <subcommand>`) mirroring the local MCP server."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .mcp_server import DeskRelayMCP

SUBCOMMAND_TO_TOOL = {
    "read-context": "read_project_context",
    "save-context": "save_project_context",
    "list-checkpoints": "list_checkpoints",
    "update-progress": "update_task_progress",
    "workflow-status": "read_workflow_status",
    "register-proposal": "register_continuation_proposal",
    "request-action": "request_authorized_action",
    "report-result": "report_execution_result",
    "cancel": "cancel_pending_tasks",
    "diagnostics": "read_diagnostics",
    "status": "read_diagnostics",
}


def _write_output(payload: dict[str, Any], output_path: str | None) -> int:
    content = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    if output_path:
        fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
    elif sys.stdout is not None:
        sys.stdout.buffer.write(content)
        sys.stdout.buffer.flush()
    else:
        return 2
    return 0


def _read_json_arg(path: str | None) -> dict[str, Any]:
    if not path:
        return {}
    if path == "-":
        raw = sys.stdin.buffer.read(262144)
    else:
        raw = Path(path).read_bytes()
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Input JSON must be an object")
    return data


def cli(store, args: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="DeskRelay --autonomy", add_help=False)
    parser.add_argument("subcommand", choices=sorted(SUBCOMMAND_TO_TOOL))
    parser.add_argument("--input", dest="input_file", default=None)
    parser.add_argument("--output", dest="output_file", default=None)
    parser.add_argument("--project", dest="project_path", default=None)
    parser.add_argument("--checkpoint-id", dest="checkpoint_id", type=int, default=None)
    parser.add_argument("--workflow-id", dest="workflow_id", type=int, default=None)
    parser.add_argument("--run-id", dest="run_id", type=int, default=None)
    parser.add_argument("--limit", dest="limit", type=int, default=25)
    try:
        parsed = parser.parse_args(args)
    except SystemExit:
        return 2

    payload = _read_json_arg(parsed.input_file)
    if parsed.project_path and "project_path" not in payload:
        payload["project_path"] = parsed.project_path
    if parsed.checkpoint_id is not None and "checkpoint_id" not in payload:
        payload["checkpoint_id"] = parsed.checkpoint_id
    if parsed.workflow_id is not None and "workflow_id" not in payload:
        payload["workflow_id"] = parsed.workflow_id
    if parsed.run_id is not None and "run_id" not in payload:
        payload["run_id"] = parsed.run_id
    if parsed.subcommand in ("list-checkpoints", "read-diagnostics", "diagnostics", "status"):
        payload.setdefault("limit", parsed.limit)

    token = os.environ.get("DESKRELAY_AGENT_TOKEN")
    server = DeskRelayMCP(store, agent_token=token)
    tool_name = SUBCOMMAND_TO_TOOL[parsed.subcommand]
    result = server.call_tool(tool_name, payload)
    return _write_output(result, parsed.output_file)
