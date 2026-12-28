# Autonomous Execution Modes

DeskRelay provides three user-controlled execution modes on the **Autonomy** sidebar page. Autonomous execution is **disabled by default** and can be halted immediately with **Emergency Stop**.

> Watch the walkthrough: [GIF preview](demo.gif) · [Full MP4 video](demo.mp4)

## 1. Manual Mode (Default)

- Every AI continuation request enters `waiting_for_approval`.
- DeskRelay displays the agent name, session ID, executable, readable arguments, working directory, and prompt.
- Nothing launches until you explicitly approve the request.

## 2. Automatic Mode

- A previously approved continuation command runs automatically **once** after you sign in to the same user account.
- Boot ID verification ensures the request executes only on a new boot within the configured window.
- Duplicate launches are blocked via an atomic SQLite `BEGIN IMMEDIATE` claim before spawning the child process.

## 3. Fully Autonomous Mode

- When a user-level background runner is explicitly enrolled, non-interactive AI tasks can run after system boot even before interactive user sign-in (where supported by the OS).
- Tasks with `requires_desktop: true` automatically defer to `waiting_for_user_session` until a graphical session is available.
- DeskRelay never enables automatic OS login, never stores plaintext OS passwords, and never runs untrusted AI commands with administrator/root privileges.

## Emergency Stop & Test Mode

- **Emergency Stop** immediately sets `autonomy_emergency_stop=true`, disables `autonomy_enabled`, deletes any pending `restart_once` entry, and cancels all non-terminal continuation runs and active workflows.
- **Test Mode** blocks all real power actions and real OS boot continuation scheduling across the UI, workflow engine, and headless runner.
