# AI Permission Management

DeskRelay uses four configurable permission levels. All elevated permissions are **disabled by default** and managed exclusively by the user in **Autonomy → Trusted AI agents and permissions**.

| Tier | Capabilities |
| --- | --- |
| `read_only` | Read checkpoints, workflow status, approved results, and redacted diagnostics. Cannot write, propose, or execute. |
| `approval_required` | Submit checkpoints, progress updates, continuation proposals, and action requests. Every execution requires explicit user approval. |
| `trusted_workflow` | Execute/advance pre-authorized workflow steps restricted to allowed projects, executables, and limits. |
| `full_access_workflow` | Manage an explicitly authorized workflow (checkpoints, proposals, authorized commands, and explicitly permitted power actions) without repeated prompts. Never grants OS admin/root privileges. |

## Token Storage & Scoping

- Tokens are generated with `secrets.token_urlsafe(32)` and shown **once** at creation.
- Only the SHA-256 hash (`token_hash`) is stored in SQLite (`agent_grants`).
- Every grant can be scoped by: agent name, allowed project directories, allowed executables, specific workflow ID, one-time usage, max executions, max restarts, max runtime, allowed power actions, and expiration timestamp.
- **Immediate revocation:** Revoking a grant (or clicking **Revoke all AI permissions**) cancels unstarted continuation runs tied to it immediately.
- **Anti-self-elevation:** No AI agent, MCP tool, or CLI command can create, modify, read, or escalate grants.
