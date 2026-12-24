# AI Agent Integration Guide

DeskRelay is **provider-independent**. It never guesses which AI agent to launch and never selects "the most recent session". The agent that performed the work must explicitly register its own continuation command and session ID.

## Required Continuation Spec Fields

| Field | Description |
| --- | --- |
| `agent_name` | Name of the agent (e.g. `Codex`, `Claude Code`, `Gemini CLI`, `Local Agent`). |
| `session_id` | Explicit unique session/thread ID (blank, wildcards, and `latest` are rejected). |
| `argv` (or `executable` + `args`) | Direct executable path and argument list (no shell expansion). |
| `project_dir` | Existing absolute project directory. |
| `working_dir` | Working directory (defaults to `project_dir`). |
| `continuation_prompt` | Optional structured prompt supplied via `DESKRELAY_CONTINUATION_PROMPT`. |
| `required_env` | List of required environment variable **names** (never values). |
| `required_files` | List of required files verified before launch. |
| `requires_desktop` | Set `true` if the tool needs X11/Wayland/interactive desktop. |
| `requires_network` | Set `true` if network connectivity must be checked before launch. |
| `auth_check_argv` | Optional non-destructive command verifying agent login status. |

## Provider Examples

- **OpenAI Codex:** `codex exec resume "<SESSION_ID>" "Read the DeskRelay checkpoint and continue."`
- **Claude Code:** `claude --print --resume "<SESSION_ID>" "Read the DeskRelay checkpoint and continue."`
- **Gemini CLI / Local / Custom:** Supply the tool's own explicit non-interactive resume command and session ID.

At launch, DeskRelay sets `DESKRELAY_PROJECT`, `DESKRELAY_CONTEXT_ID`, `DESKRELAY_RUN_ID`, `DESKRELAY_SESSION_ID`, and (when present) `DESKRELAY_CONTINUATION_PROMPT`. It always strips `DESKRELAY_RUN_KEY` and never passes grant tokens in command arguments.
