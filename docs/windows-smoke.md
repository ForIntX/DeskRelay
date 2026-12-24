# Windows x64 build and smoke tests

Use Windows 10 or 11 x64 with a standard user account, Python 3.12 x64 and a clean virtual environment. Run PowerShell in the repository root. Sign out of any existing DeskRelay tray instance before testing normal launches. The smoke command uses a separate temporary database.

## Build and verify

```powershell
py -3.12 -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -e ".[build]"
& $python -m unittest discover -s tests -v
& $python launch.py --smoke-test
& $python scripts/build.py
$p = Start-Process .\dist\DeskRelay\DeskRelay.exe -ArgumentList "--smoke-test" -PassThru -Wait
if ($p.ExitCode -ne 0) { throw "DeskRelay smoke test failed with exit code $($p.ExitCode)" }
Get-Content "$env:LOCALAPPDATA\DeskRelay\logs\deskrelay.log" -Tail 20
```

Stop on any command failure. Check the log for `smoke passed frozen=True`. The smoke test imports WinRT projection modules, enumerates windows and opens each page. It never initiates a power action. Keep the entire `dist\DeskRelay` folder together. To build a setup EXE with Inno Setup 6 already installed, run the following command.

```powershell
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" packaging\windows.iss
```

The installer is `artifacts\DeskRelay-Windows-x64-Setup.exe`. The [CI workflow](../.github/workflows/build.yml) also installs it, verifies the Start menu shortcut, smoke-tests the installed executable and uninstalls it. The CI-only PowerShell script assumes a disposable runner. The two-window fixture uses Win32. The restore fixture uses the .NET Framework C# compiler if available and closes its own window after four seconds.

## Run the Windows regression suite

With the dependencies above and DeskRelay installed, run the following from the repository root. This uses a temporary database and needs no elevation.

```powershell
& $python scripts\test_windows.py
```

To test a local build instead, append `--exe .\dist\DeskRelay\DeskRelay.exe`. The runner executes the complete unittest suite, queries the actual Windows media service on a worker thread, then checks source and executable startup in separate processes. It verifies fresh log entries for each smoke run. A missing executable, a failed stage, a timeout or a skipped unit test makes the run fail. The desktop fixture requires the Windows .NET Framework x64 C# compiler.

Each run writes a new folder under `%LOCALAPPDATA%\DeskRelay\tests`. The suite mocks power actions. The hidden-window test starts two disposable Python processes and checks that the second exit triggers exactly one simulated shutdown request. A successful media query with zero sessions only confirms access to the service. Use the interactive checklist for real playback and desktop behavior.

## Interactive checklist

Record the commit, Windows edition/build, architecture, source or installed build, and browser/player version. Repeat with English and Turkish on an isolated test account. Keep **Test mode** on for all power-action selections. Never use a real power action on a development machine.

- [ ] Launch `& $python launch.py` and the installed build separately. Switch language. Confirm settings, notes, history and any legacy database survive restarting. Check **Settings → Open Logs Folder**. Logs rotate at 1 MiB with three backups. Check for error codes and state transitions. Do not share the SQLite file or private application data.
- [ ] Open two windows of one editor, File Explorer, a browser, and a packaged Store app. In **My workspace → Current session**, allow two scans. Check one entry per identity, including minimized windows. Check that shell surfaces, hidden utilities, inaccessible processes and DeskRelay do not hide other apps. Pin the session.
- [ ] In a disposable account enable sign-in startup and restore. Exclude one app. Sign out and back in after saving work. Verify the previous list, exclusions and one launch per missing app. Check a missing executable and a slow app. A launch without a matching window after eight seconds is reported as unverified. Disable the startup options after testing.
- [ ] Start two disposable processes in PowerShell using `Start-Process powershell.exe -ArgumentList '-NoProfile -Command Start-Sleep 40' -PassThru` with different durations. Select both PIDs. Minimize to the tray. Check one countdown after both exit. Snooze for five minutes, then cancel. Repeat with the notification action and test mode off. Check the tray, History, and in-app fallback. OS notification settings can suppress banners.
- [ ] With **Test mode** enabled try a failing command such as `powershell.exe -NoProfile -Command "exit 7"`. Expect a failure and no final action. Repeat with a launcher that leaves a child running. Confirm tracking waits for observed descendants. A process that disappears completely between snapshots can be missed. For long pipelines prefer a command that waits for all workers and returns their exit status.
- [ ] In Chrome, Edge, Firefox and a native player, use a known finite local clip. Check normal playback, 0.5× and 2×, pause, buffering, seeking, looping, track changes, closing the tab, and two simultaneous sessions from one app. Repeat with the browser minimized. An unverified end must never start a countdown. Some browsers report only a pause or remove the session at the end. Those cases cannot establish natural completion.
- [ ] Select shutdown, lock and sleep **only in Test mode**. Check the skipped-action notification, persistent reminder and test history. In real mode open the review dialog and select **Go back**. Do not confirm. Actual OS lock, sleep, shutdown, permission policy and unsaved-document prompts require a separate, explicitly authorized lab test. A recorded request does not prove a power transition.

## Autonomous AI continuation (Package 7)

- [ ] Confirm Package **7** is shown in the sidebar and all 5 pages open (`My workspace`, `After jobs finish`, `History`, `Settings`, `Autonomy`).
- [ ] In **Autonomy**, verify Windows Task Scheduler status (`ONLOGON` / optional `S4U` `ONSTART`) and interactive desktop status display cleanly.
- [ ] Verify `DeskRelay.exe --autonomy status --output status.json` writes a valid JSON report without overwriting an existing file.
- [ ] Verify `DeskRelay.exe --mcp` responds to JSON-RPC `initialize` and `ping` over stdio.
- [ ] Verify **Test mode** prevents real power actions and real scheduled continuations, and **Emergency stop** cancels pending runs immediately.
- [ ] Verify Windows Credential Manager stores notification secrets without writing plaintext tokens to SQLite.
