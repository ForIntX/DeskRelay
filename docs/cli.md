# DeskRelay CLI Reference

For AI agents that do not support MCP, DeskRelay provides a full CLI fallback plus all legacy commands.

## Autonomy CLI Fallback

```sh
DeskRelay --autonomy <subcommand> [--input file.json|-] [--output new-file.json] \
  [--project DIR] [--checkpoint-id ID] [--workflow-id ID] [--run-id ID] [--limit N]
```

Subcommands:

- `read-context`
- `save-context`
- `list-checkpoints`
- `update-progress`
- `workflow-status`
- `register-proposal`
- `request-action`
- `report-result`
- `cancel`
- `diagnostics` / `status`

Set `DESKRELAY_AGENT_TOKEN` in the environment to authenticate with a scoped grant. `--output` refuses to overwrite existing files. Exit code `0` indicates success; `2` indicates validation or permission rejection.

## Headless Autonomous Runner

```sh
DeskRelay --autonomous-runner [--once]
```

Runs without a graphical display, acquires an exclusive `runner.lock`, respects Test Mode and Emergency Stop, recovers interrupted runs, processes eligible post-boot continuations, and advances active workflows.

## Legacy Compatible Flags

- `DeskRelay --save-context <file.json|-> [--resume-with <program> <args...>]`
- `DeskRelay --read-context <project-dir> [new-output.json]`
- `DeskRelay --verify-context <id> <sha256>`
- `DeskRelay --after-restart <saved-name>`
- `DeskRelay --request-after-restart <program> <args...>`
- `DeskRelay --request-context-resume <checkpoint-id>`
- `DeskRelay --mcp`
