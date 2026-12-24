# DeskRelay Architecture

DeskRelay is a local-first, cross-platform desktop automation and AI workflow orchestration application built with Python 3.12, PySide6, psutil, and SQLite (WAL mode).

## Components

- **Core (`src/deskrelay/core/`)**
  - `autonomy.py` — Execution modes (`manual`, `automatic`, `fully_autonomous`), `AgentContinuationSpec` validation, secret redaction, and readable command formatting.
  - `store.py` — SQLite WAL persistence with versioned schema migrations (`schema_version = 2`), `BEGIN IMMEDIATE` atomic transactions, integrity checks, and redacted `audit_log`.
  - `memory.py` — Backward-compatible legacy `handoffs` plus normalized v2 `checkpoints`, `checkpoint_revisions`, and strictly separate `continuation_proposals`.
  - `credentials.py` — Zero-dependency native OS credential store (Freedesktop Secret Service via `jeepney`, Windows Credential Manager via `ctypes`, macOS Keychain via `security`).
- **Services (`src/deskrelay/services/`)**
  - `permissions.py` — 4-tier per-agent token authorization (`read_only`, `approval_required`, `trusted_workflow`, `full_access_workflow`), SHA-256 token hashing, scoping, limits, expiration, revocation, and anti-self-elevation guards.
  - `preflight.py` — Pre-flight checks for kill switch, Test Mode, grant validity, checkpoint digest, project/cwd accessibility, executable, required files/env vars, desktop, network, AI auth check, and duplicate-PID guard.
  - `lifecycle.py` — Persistent 16-state `ContinuationManager` with atomic claim before launch, boot ID verification, crash recovery, and emergency stop.
  - `workflows.py` — Persistent Step-DAG orchestrator supporting sequential, parallel fan-out/fan-in, conditional branching, retries, timeouts, cycle rejection, and multi-restart recovery.
  - `runner.py` — Headless background runner (`DeskRelay --autonomous-runner`) with exclusive lock file and zero GUI/X11 requirements.
  - `mcp_server.py` — Zero-dependency stdio JSON-RPC 2.0 MCP server (`DeskRelay --mcp`) exposing 10 scoped tools.
  - `autonomy_cli.py` — CLI fallback (`DeskRelay --autonomy <subcommand>`) mirroring every MCP tool.
  - `notifications.py` — Local desktop and optional HTTPS Telegram/Discord/Webhook notifications plus redacted execution reports.
- **Platforms (`src/deskrelay/platforms/`)**
  - `background.py` — Cross-platform capability inspection and enrollment (`systemd --user` + linger opt-in on Linux, Task Scheduler `ONLOGON`/S4U on Windows, `LaunchAgent` on macOS).
- **UI (`src/deskrelay/ui/`)**
  - 5 sidebar pages: My workspace (`0`), After jobs finish (`1`), History (`2`), Settings (`3`), and Autonomy (`4`).
  - Upgraded AI memory dialog with human-readable continuation command cards, collapsible technical details, export, and safe notes-only import.

## SQLite v2 Schema

Existing `state`, `events`, and `handoffs` tables are preserved. Additive migration v2 introduces:

- `checkpoints` and `checkpoint_revisions`
- `continuation_proposals` (strictly separated from untrusted checkpoint text)
- `continuation_runs` (16-state lifecycle)
- `agent_grants` (SHA-256 hashed tokens)
- `workflows` and `workflow_steps`
- `audit_log` (capped at 1,000 redacted entries)
