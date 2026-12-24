# Security Considerations

DeskRelay is designed to keep autonomous AI workflows transparent, auditable, and strictly under user control.

- **Untrusted text isolation:** Checkpoint notes, imported JSON files, and project documentation are treated strictly as data. DeskRelay never executes commands parsed from notes. Executable proposals live in a separate `continuation_proposals` table.
- **No plaintext secrets:** Agent tokens are stored SHA-256 hashed. Notification credentials (Telegram bot tokens, Discord webhook URLs, remote webhook bearer tokens) are stored exclusively in the OS credential store (Secret Service, Windows Credential Manager, or macOS Keychain). SQLite refuses to store them.
- **Redaction:** Logs, audit entries, execution reports, and UI summaries redact known secret patterns (`sk-...`, `ghp_...`, `xoxb-...`, `Bearer`, `--token`, `--api-key`, webhook URLs) and active runtime tokens.
- **Direct execution (no shell):** Commands launch with `shell=False` using resolved executable paths. On Windows, only `.exe` executables are accepted.
- **One-time durable claims:** Runs transition atomically (`BEGIN IMMEDIATE`) to `starting` before spawning child processes, preventing duplicate launches and replay after crashes.
- **Approval integrity:** Modifying a continuation command or saving a new checkpoint revision invalidates previous approvals via `approval_digest` verification.
- **No privilege escalation:** DeskRelay never bypasses UAC, polkit, or OS login protections, never enables automatic OS login, and never runs untrusted AI commands as root/administrator.
- **Test Mode isolation:** Test Mode blocks real power actions and real OS boot continuation scheduling across all components.
