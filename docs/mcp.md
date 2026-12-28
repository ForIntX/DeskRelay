# Local MCP Server Integration

DeskRelay includes a zero-dependency local Model Context Protocol (MCP) server over stdio (`DeskRelay --mcp`) using JSON-RPC 2.0. It supports both newline-delimited JSON-RPC and `Content-Length` framed stdio messages.

The current Windows installer uses a GUI executable without console streams. For MCP on Windows, use the source installation and point the client at the virtual environment’s `python.exe` with the absolute path to `launch.py` followed by `--mcp`.

## Configuration Example

```json
{
  "mcpServers": {
    "deskrelay": {
      "command": "/path/to/DeskRelay",
      "args": ["--mcp"],
      "env": {
        "DESKRELAY_AGENT_TOKEN": "<optional-scoped-grant-token>"
      }
    }
  }
}
```

Unauthenticated connections are strictly capped at `read_only` (for read tools) and `approval_required` (for proposals).

## Available Tools

1. `read_project_context` — Read the latest structured checkpoint for a project.
2. `save_project_context` — Save a new data-only checkpoint revision.
3. `list_checkpoints` — List checkpoints, optionally filtered by project path.
4. `update_task_progress` — Append a revision updating tasks, test results, and execution state.
5. `read_workflow_status` — Read workflow, step, and continuation run status/reports.
6. `register_continuation_proposal` — Register an explicit agent-owned continuation spec separately from notes.
7. `request_authorized_action` — Request scheduling of a proposal (enforces user approval & grant limits).
8. `report_execution_result` — Record a structured result summary for a continuation run.
9. `cancel_pending_tasks` — Cancel pending runs or workflows in the agent's authorized scope.
10. `read_diagnostics` — Read approved, redacted diagnostic summaries and audit entries.

## Security Guarantees

- No unrestricted shell execution tool.
- No network listener (local stdio only).
- No tool can view, create, modify, or elevate permission grants.
- `DESKRELAY_AGENT_TOKEN` is read once at startup and removed from the process environment.
