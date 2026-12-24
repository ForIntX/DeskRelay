# Troubleshooting Guide

## Linux

- **Pre-login execution shows `Linger=no`:** Install the user service from **Autonomy → Install background runner**, then enable lingering with **Enable pre-login execution** (or run `loginctl enable-linger $USER` manually if polkit prompts).
- **Encrypted home directory detected:** Pre-login execution is deferred until you sign in so the home directory is unlocked.
- **Wayland session:** Interactive window discovery is limited to X11/`wmctrl`, but CLI/MCP continuations and headless jobs work normally.
- **Secret Service unavailable:** On headless sessions without a D-Bus keyring, external notification secrets can be provided via `DESKRELAY_TELEGRAM_BOT_TOKEN`, `DESKRELAY_DISCORD_WEBHOOK_URL`, or `DESKRELAY_WEBHOOK_TOKEN`.

## Windows

- **S4U pre-login task cannot access credentials or GUI:** Windows S4U tasks run without DPAPI user credentials or an interactive desktop. Tasks requiring a desktop automatically defer to `waiting_for_user_session`.
- **Scheduled task creation denied:** Standard user policies may restrict `ONSTART` boot tasks; use `ONLOGON` (Automatic Mode) instead.
- **Windows GUI executable stdout:** Use `--output new-file.json` with `--autonomy` CLI commands.

## General

- **Continuation stays in `waiting_for_dependencies`:** Check the Autonomy page run details for missing network, required env var names, required files, or failed `auth_check_argv`.
- **Continuation cancelled with `checkpoint_changed`:** A newer checkpoint revision was saved after registration. Re-register and re-approve the proposal.
- **Logs location:** Open **Settings → Open Logs Folder** (`~/.local/state/deskrelay/logs` on Linux, `%LOCALAPPDATA%\DeskRelay\logs` on Windows, `~/Library/Logs/DeskRelay` on macOS).
