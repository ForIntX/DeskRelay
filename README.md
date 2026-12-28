# DeskRelay

**Restore your workspace and choose what happens when your jobs finish.**

Start a video export, leave yourself a note, and let DeskRelay shut down your computer when the export succeeds. Next time you sign in, you can see where you left off and reopen the apps you need.

[Download DeskRelay](https://github.com/ForIntX/DeskRelay/releases) · [Demo video](docs/demo.mp4) · [Installation](#installation) · [First run](#try-it-in-test-mode) · [Autonomous AI continuation](docs/autonomy.md) · [MCP integration](docs/mcp.md) · [Screenshots in English and Turkish](docs/README.md) · [Development](#development)

## Demo walkthrough

[![DeskRelay and Autonomy walkthrough preview](docs/demo.gif)](docs/demo.mp4)

[Watch the full-resolution MP4 (1180×800, 48 s)](docs/demo.mp4) — covers **My workspace**, **AI memory** (readable continuation cards & technical details), **After jobs finish** (Test mode), **Autonomy** (safe demo, modify/approve, Step-DAG workflows, redacted execution report), **permissions**, and **Emergency stop**.

![DeskRelay workspace with notes and a list of apps from the previous session](docs/en/workspace.png)

**Beta 2.0.0b2** · Tested on Linux Mint 22.1 Cinnamon with X11. Windows, macOS and other Linux distributions still need device testing. Project data stays local. Optional notifications can send updates to services you configure.

## Installation

Open [GitHub Releases](https://github.com/ForIntX/DeskRelay/releases), select a beta and download the file for your system under **Assets**. The source code archives are for developers. Packaged builds include Python. Your operating system may ask for installation approval or an administrator password.

| System | Package | How to install |
| --- | --- | --- |
| Windows x64 | `DeskRelay-Windows-x64-Setup.exe` | Select **Install**. Open DeskRelay from the Start menu. |
| macOS on Apple silicon | `DeskRelay-macOS-arm64.pkg` | Follow the installer and open DeskRelay from Applications. |
| macOS on Intel | `DeskRelay-macOS-x86_64.pkg` | Follow the same steps. Check **About This Mac** if you are unsure which chip you have. |
| Linux Mint, Ubuntu or Debian x86-64 | `DeskRelay-amd64.deb` | Open in a graphical package manager and select **Install**. |
| Fedora x86-64 | `DeskRelay-x86_64.rpm` | Open in a software center that supports local packages and select **Install**. |

The portable `DeskRelay-x86_64.AppImage` may require execute permission and FUSE. For systems without FUSE, try `./DeskRelay-x86_64.AppImage --appimage-extract-and-run`.

Windows builds currently lack a publisher signature. macOS builds lack Developer ID signing and Apple notarization. If your system blocks a package, keep your security settings enabled and wait for a signed release.

### Language

DeskRelay starts in English. Select **Settings → Language → Türkçe** to switch to Turkish, or **Ayarlar → Dil → English** to switch back. The setting takes effect immediately and persists across restarts. Switching preserves notes, commands, filenames, queued jobs and the active countdown.

On your first regular launch, choose settings and follow the highlighted sidebar buttons to explore your workspace, job monitoring and history. Changes save immediately. You can skip the tour or return to **Settings → Replay tour** at any time.

[Preview the tour](docs/en/tour.png) · [Türkçe tanıtım](docs/tr/tour.png) · [View language settings](docs/en/settings.png) · [Compare both interfaces](docs/README.md)

## Try it in test mode

1. Open **After jobs finish** and leave **Test mode** checked.
2. Select **Command** and enter `sleep 5` on Linux or macOS. On Windows, enter `powershell.exe -NoProfile -Command "Start-Sleep 5"`.
3. Choose **Add to list**, set the delay to 10 seconds and select **Start monitoring**.
4. After the command and countdown finish, open **History** and look for **Test complete**.

**Settings → Start in Test mode by default** updates the monitoring checkbox immediately and saves your choice across restarts. The checkbox on the monitoring page is a temporary override. You cannot change the mode of an active job.

A reminder appears each time monitoring starts in Test mode. **Don’t show again** hides future reminders while keeping Test mode active. To restore reminders, enable **Settings → Show a reminder each time monitoring starts in Test mode**.

> If you choose Shut down in Test mode, the status explicitly says your computer will not shut down.
>
> **Test mode runs the commands you enter.** It skips the final action. Canceling monitoring does not stop commands that have already started. Save your work before enabling a real shutdown.

![Three jobs in test mode with one complete and two running](docs/en/monitoring.png)

## Restore a workspace

In **My workspace**, record what you finished and your next step. Both notes save as you type and are shared across sessions. Select apps from up to five previous nonempty sessions, then choose **Open selected**. Use **Pin this session** before closing apps to keep the current list.

If DeskRelay exits unexpectedly, the recovered session keeps the last saved app list. Interrupted monitoring appears in history. Commands and countdowns do not restart automatically.

In **Settings**, you can enable startup at sign-in, automatic restore and tray behavior. Move DeskRelay to a permanent location before enabling startup. Reopening documents and browser tabs depends on each app’s own settings.

## Autonomous AI session continuation

DeskRelay includes a provider-independent autonomous continuation and workflow orchestration system on the **Autonomy** sidebar page. Any AI agent (OpenAI Codex, Claude Code, Gemini CLI, local or custom CLI agents) can save structured project checkpoints, register its own explicit session-continuation command, request authorized power actions, and resume after boot under user control.

- [Architecture](docs/architecture.md) · [Execution modes](docs/autonomy.md) · [AI agent integration](docs/agent-integration.md)
- [MCP server](docs/mcp.md) · [CLI fallback](docs/cli.md) · [Permissions & tokens](docs/permissions.md)
- [Step-DAG workflows](docs/workflows.md) · [Security](docs/security.md) · [Troubleshooting](docs/troubleshooting.md)

## Resume a project with AI memory

Open **AI memory** on the workspace page. Choose **New checkpoint** to save the project folder, where you left off and what to do next. **Update** adds a revision. Older entries remain available until you delete them. **Copy notes** lets you share a selected revision with another tool. Notes stay in the local database and never run as commands. Keep credentials out of them.

[English preview](docs/en/memory.png) · [Türkçe önizleme](docs/tr/memory.png)

An agent can save a UTF-8 JSON file of up to 64 KiB. Use an existing project folder. Only `project`, `current` and `next` are required.

```json
{
  "project": ".",
  "name": "DeskRelay",
  "agent": "Codex",
  "reference": "Package 5",
  "done": "Ran the test suite.",
  "current": "The sign-in test is ready.",
  "next": "Sign in and check the record number.",
  "issues": "Waiting for an interactive desktop."
}
```

Run these commands from the project folder using the path to your installed executable.

```sh
DeskRelay --save-context checkpoint.json
DeskRelay --read-context . latest.json
```

The second command writes the latest checkpoint for the folder to a new file. It refuses to overwrite a file. Console builds also accept `-` for input and print JSON if you omit the output filename. Use files with the Windows GUI executable. A missing record or invalid input returns exit code 2.

To check the saved revision before a final action, select it and choose **Add check to job list**. Review the action and start monitoring. DeskRelay checks the record and project folder again during the countdown. A newer revision, a missing folder or a failed check cancels the action. Saving notes alone never starts monitoring or grants an agent permission to run a command.

The agent that completed the work can attach its own return command with `--save-context checkpoint.json --resume-with <program> <arguments...>`. Approve it once in the shutdown or restart review, or submit the saved ID during a monitored restart. [See the agent handoff guide](docs/restart.md#let-the-agent-that-finished-a-job-propose-its-own-return-command).

## Monitor jobs

**All jobs** refreshes every two seconds while open. Search by name, job type, source or process ID. Select multiple rows with Ctrl or Command and choose **Add to list**. You can combine sources in a single list.

![Live processes and media alongside three selected jobs and the four final actions](docs/en/job-list.png)

| Source | What counts as completion |
| --- | --- |
| Command | DeskRelay starts the executable directly without a shell and checks for exit code zero. |
| Process | DeskRelay waits for the selected process to exit. On Windows it also waits for observed child processes and cancels the action on a nonzero exit or failed read. It cannot verify whether a task inside a long-running app succeeded. |
| Codex | DeskRelay reads local session logs to track an active turn. Search for `Codex` to see these jobs. |
| Media | DeskRelay tracks playback to the end. Closing the player early or switching tracks does not count as completion. |
| Partial download | Information only. A temporary file disappearing cannot confirm success or trigger a power action. |

### Manage the job list

Drag the divider to resize the panels. **Expand** gives the list the full width. **Side by side** restores both panels. **Remove** takes a job off the list and leaves the process running.

**Hide** keeps your selections while you add more jobs. **Show list** displays the count in the upper right. If the list is hidden, **Review list** brings it back before you start monitoring.

[All jobs](docs/en/all-jobs.png) · [Hidden list](docs/en/hidden-list.png) · [Command editor](docs/en/command.png)

### Run a task chain

1. In **After jobs finish → Command**, add two or more commands to the list. Each executable and working folder must already exist. Use tools that return a nonzero exit code when they fail.
2. Set the delay and open **Task chain…**. Use **Move up** and **Move down** to order the steps. **Run in parallel** on the main page starts independent commands together.
3. Optionally choose a step after which to restart. Enable **Start DeskRelay when I sign in** first. Choose **On success** for the final action and **On failure** to stop with or without a notification.
4. Review the order and countdown. **Test mode runs commands**. With a restart selected, it stops at the restart boundary and skips later commands. A real run applies the delay before the restart and again before the final action.

For example, build a package, install it, restart once and run its tests. Choose **Shut down** on success and **Stop and notify** on failure. A failed install prevents a restart. A failed test leaves the computer running. Check **History** for the step number and result.

[English preview](docs/en/task-chain.png) · [Türkçe önizleme](docs/tr/task-chain.png)

Only command jobs can form a chain. No AI grant or separate sign-in command is needed. DeskRelay saves only the remaining commands in the local database before requesting a restart. Keep secrets out of arguments. Sign in to the same account under the [one-time startup rules](#restart-and-run-one-command-after-sign-in). Canceling monitoring skips all later steps and leaves the current process running. A failed or interrupted chain never retries automatically.

### Choose a final action

Choose a notification, screen lock, sleep, shutdown or restart. **View details** shows every job, command and working directory. To apply a real action, turn off **Test mode**. For lock, sleep, shutdown and restart, select **Review and start** and verify the action and delay before confirming. **Go back** lets you edit the selection before any command starts.

![Confirmation dialog showing a 30-second shutdown delay and the selected processes](docs/en/action-confirmation.png)

### Restart and run one command after sign-in

[Try a safe end-to-end test and see the Linux and Windows agent commands](docs/restart.md).

1. Enable **Settings → Start DeskRelay when I sign in** if you want a follow-up command.
2. Add the work under **After jobs finish**. For a download, use **Command** with a tool that reports failure through its exit code, for example `curl --fail --location --output file.zip https://example.org/file.zip` with your own trusted URL. Watching an existing browser process cannot verify that a particular download succeeded.
3. Select **Restart → Run at sign-in…**. Choose **Run once**, enter a command such as `python -m unittest discover`, choose the project folder and review the resolved executable and arguments. Click **Apply**. **No command** restarts without a follow-up.
4. **Test mode** runs the original jobs but skips both restart and the follow-up. For a real run, save your work, disable Test mode, check the delay and confirm.
5. Sign in to the same account. Check **History** for the result. Keep DeskRelay running to record the exit status. Configure the test runner to write its own report if you need output.

A local script or AI tool can also submit a command during a real, confirmed run. Choose **Wait for a command during this run** before starting. DeskRelay waits for both the jobs and one accepted command, even with zero delay. Any process running as your user can submit while this option is active. Use only trusted programs and project folders.

- To preapprove a fixed command, enter it under **Run once**, give it a unique name such as `tests` and select **Approve and save by name**. Select that name and **Revoke approval** to delete it. In wait mode, `DeskRelay --after-restart tests` selects that exact saved program, arguments and folder without another prompt.
- To request a new command with the default approval prompt, run `DeskRelay --request-after-restart python -m unittest discover` from the project directory. Review the proposed executable, arguments and working folder in DeskRelay. Rejecting it cancels monitoring.

For one unattended proposal, enable **Settings → AI full access · one run**, select **Wait for a command during this run** and choose the trusted command in the final review. That tool and its children can submit one new sign-in command without a second approval prompt. The option starts off and resets after monitoring. [See how the one-run key works](docs/restart.md#delegate-one-command-to-a-trusted-tool).

Use the installed executable path in place of `DeskRelay`, or use `python launch.py` from source. Exit code 0 means the proposal reached the active monitor. Code 2 means the request was rejected. A proposal cannot start monitoring, change the power action or replace a pending proposal. Arguments are passed directly without shell expansion. Windows requires an executable ending in `.exe`. Commands are stored locally in the user database, so keep credentials out of arguments.

The one-time command is saved only after the countdown. A failed restart request clears it. The next automatic login must report a different boot that began within ten minutes of the request. You can sign in later. A manual launch first, an unverifiable boot or a failed command consumes the request without retry. DeskRelay cannot distinguish two different restarts within that short interval if the first one never launched DeskRelay. It does not sign you in or restore an AI conversation by itself.

The progress bar counts each job equally. The countdown starts when all jobs finish. A zero delay applies the action immediately. You can cancel or snooze for five minutes, including from the tray on supported desktops. A power request in **History** records the request only. The operating system may still prevent the action.

### Find running work

DeskRelay identifies common tools from the process name and a few arguments. Automatic discovery keeps full command lines out of the list and history. For a build with several child processes, select the parent process that manages the build. Use **Command** when you need to check the exit code.

| Job type | Examples |
| --- | --- |
| Downloads and transfers | wget, aria2c, yt-dlp, rsync, scp, robocopy, curl |
| Builds | make, ninja, MSBuild, cargo build, npm run build |
| Media and archives | ffmpeg, HandBrakeCLI, tar, 7z, zip |
| Packages and scripts | python -m pip install, npm install, Python, Bash, PowerShell |
| Terminal jobs | Other terminal commands running for at least a minute on Linux or macOS, with some interactive tools excluded |

**All jobs** also lists `.crdownload`, `.part` and `.download` entries modified in the Downloads folder within the last 24 hours. These may be paused or abandoned.

## Media completion

Play your video and open **After jobs finish → Media**. On Windows and Linux, DeskRelay uses the system media controls to find playing sessions. If there is one eligible browser stream and no other playing session, DeskRelay suggests it. Check the title and start monitoring in Test mode.

DeskRelay monitors the selected video even when autoplay is enabled. If the player clears its timeline before reporting a verified stop, DeskRelay may ask you to confirm that the video finished. Without confirmation, the action stays blocked. See [media monitoring and autoplay](docs/media.md) for details.

## Platform support

| Platform | Workspace and media support |
| --- | --- |
| Linux X11 | Window discovery uses `wmctrl`. Launching apps uses `gio`. DeskRelay can detect VS Code and Nemo folders. Media players must report duration and position over MPRIS. |
| Linux Wayland | Use **My list** for manual selection and automatic restore. Automatic window discovery is disabled. |
| Windows | Win32 window discovery and Windows media sessions. Ambiguous sessions from the same app are disabled. A verified stop at the endpoint must follow observed progress. A pause or a disappearing session does not establish completion. Media support requires Python 3.11 or newer when running from source. |
| macOS | AppKit window discovery and saved files in QuickTime Player. Enable QuickTime tracking in **Media** each session. Some features require Automation or Accessibility permission. |

Select a playing item in **Media** or **All jobs**. Start with `--media` to open the media tab directly. When available, the row shows playback progress and estimated time remaining.

On Linux, native looped tracks and players missing timing data may still appear. Without a playback session, DeskRelay can use X11 window titles to find YouTube and `pactl` to detect browser audio. Audio may come from another tab. Rows without a verifiable end are disabled. Hover over the status for details.

## Local data and upgrades

DeskRelay stores notes, app paths, recovery data and up to 50 monitoring events in an unencrypted SQLite database named `deskrelay.sqlite3`.

| System | Default data directory |
| --- | --- |
| Linux | `~/.local/share/DeskRelay` |
| Windows | `%LOCALAPPDATA%\DeskRelay` |
| macOS | `~/Library/Application Support/DeskRelay` |

Existing installations keep using `Devam2/devam.sqlite3`. On Linux, DeskRelay can import notes, the last app list, history and some preferences from Devam 1 while preserving the original files. Disable startup for the old version to avoid launching both.

## Development

Use Python 3.12 for the following steps. On Ubuntu 24.04, install the desktop dependencies first.

```sh
sudo apt install python3-venv libegl1 libgl1 libxcb-cursor0 libxkbcommon-x11-0 wmctrl libglib2.0-bin
```

### Linux and macOS

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python launch.py
```

### Diagnostics and desktop testing

Open **Settings → Open Logs Folder**. Detailed diagnostic logging is off by default. Enable it for playback positions, rates and exception locations. Rotation keeps the active 1 MiB file and up to three backups.

| Platform | Diagnostic directory |
| --- | --- |
| Windows | `%LOCALAPPDATA%\DeskRelay\logs` |
| Linux | `$XDG_STATE_HOME/deskrelay/logs` or `~/.local/state/deskrelay/logs` |
| macOS | `~/Library/Logs/DeskRelay` |

Windows users can add a folder to the manual workspace list. Relaunching an executable does not guarantee recovery of its tabs, documents, folders or individual windows. See the [Windows](docs/windows-smoke.md) and [Linux](docs/linux-smoke.md) checklists.

### Windows PowerShell

See the [Windows build instructions and interactive checklist](docs/windows-smoke.md). Windows diagnostics are available under **Settings → Open Logs Folder** in `%LOCALAPPDATA%\DeskRelay\logs`.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe launch.py
```

### Tests and packaging

Activate the virtual environment and run the following commands from the repository root.

```sh
python -m pip install -e ".[build]"
python -m unittest discover -s tests -v
python scripts/build.py
```

**Check your package number** below the beta version in the sidebar. The same number appears in the startup log. Each release uses one integer across Linux, Windows and macOS. Before preparing the next release, run `python scripts/build.py --next-package` once and commit the updated `src/deskrelay/build_info.py`. Building, reinstalling or reopening that release keeps its number.

For a per-user Linux install, quit the old version and run `python3 packaging/install_user.py --shortcuts` after building. Use this method separately from DEB or RPM installations. The installer places the bundle in `~/.local/share/deskrelay-desktop/current`, preserves the startup preference, backs up legacy entries and creates one local launcher at `shortcuts/DeskRelay.desktop`.

The [build workflow](.github/workflows/build.yml) prepares Windows x64, Intel and Apple silicon macOS, and Linux x86-64 packages. It stores test artifacts without publishing releases. The smoke test opens all four pages with a temporary profile and does not request a power action.

The [Windows build script](scripts/build.py) collects the WinRT projections automatically. Sign in to GitHub, open **Actions → Build and test DeskRelay**, choose a successful run for your revision, then download **DeskRelay-windows-latest** under **Artifacts**. Extract the ZIP to find the setup executable. Test reports are in the separate **tests-…** artifacts.

Before each release, check the workflow results for the same commit. The workflow covers Windows setup and removal, macOS installation and bundle verification, and Linux package installation, X11 startup and removal on Ubuntu 22.04 and 24.04, Debian 12 and 13, and Fedora.

Also test the graphical installer, language persistence, sign-in, updates, note retention and removal on actual devices. Record X11 and Wayland results separately. Check package signatures and OS prompts with a clean account. Verify media and power actions on a dedicated test device after saving all work.

[Core](src/deskrelay/core/) · [Platform integrations](src/deskrelay/platforms/) · [Services](src/deskrelay/services/) · [Interface](src/deskrelay/ui/) · [Tests](tests/) · [Packaging](packaging/)

## Verify downloads

Beta installers do not have a Windows or Apple publisher signature. GitHub build attestations let you check the repository and workflow that prepared a download. They do not remove operating system warnings. For example, use GitHub CLI on the downloaded installer.

```sh
gh attestation verify DeskRelay-Windows-x64-Setup.exe --repo ForIntX/DeskRelay
```

Compare the SHA-256 digest of your file with its entry in `SHA256SUMS`. On Windows use `Get-FileHash`, on macOS use `shasum -a 256`, and on Linux use `sha256sum`.

## Prepare a beta

1. Push to `main` and wait for **Build and test DeskRelay** to pass. Find the run ID in its URL.
2. Open **Actions → Prepare DeskRelay beta → Run workflow** on `main`. Enter the successful run ID. Leaving it blank selects the latest successful main build, which may be older than the latest commit.
3. The workflow reads the beta version from `pyproject.toml`, checks all six files, writes checksums and creates a draft prerelease. You can also push a matching tag such as `v2.0.0b2` on a tested commit.
4. Review the target commit, installation warnings and assets in **Releases**. Publication is manual.
