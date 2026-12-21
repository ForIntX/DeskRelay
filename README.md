# DeskRelay

**Restore your workspace and choose what happens when your jobs finish.**

Start a video export, leave yourself a note, and let DeskRelay shut down your computer when the export succeeds. Next time you sign in, you can see where you left off and reopen the apps you need.

[Download DeskRelay](https://github.com/ForIntX/DeskRelay/releases) · [Installation](#installation) · [First run](#try-it-in-test-mode) · [Screenshots in English and Turkish](docs/README.md) · [Development](#development)

![DeskRelay workspace with notes and a list of apps from the previous session](docs/en/workspace.png)

**Beta 2.0.0b1** · Tested on Linux Mint 22.1 Cinnamon with X11. Windows, macOS and other Linux distributions still need device testing. DeskRelay stores your data locally and does not sync it between computers.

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

[View language settings](docs/en/settings.png) · [Compare both interfaces](docs/README.md)

## Try it in test mode

1. Open **After jobs finish** and leave **Test mode** checked.
2. Select **Command** and enter `sleep 5` on Linux or macOS. On Windows, enter `powershell.exe -NoProfile -Command "Start-Sleep 5"`.
3. Choose **Add to list**, set the delay to 10 seconds and select **Start monitoring**.
4. After the command and countdown finish, open **History** and look for **Test complete**.

> **When monitoring starts in test mode, DeskRelay sends a desktop notification and keeps a reminder on screen.** If you choose Shut down, the reminder explicitly says your computer will not shut down.
>
> **Test mode runs the commands you enter.** It skips the final action. Canceling monitoring does not stop commands that have already started. Save your work before enabling a real shutdown.

![Three jobs in test mode with one complete and two running](docs/en/monitoring.png)

## Restore a workspace

In **My workspace**, record what you finished and your next step. Both notes save as you type and are shared across sessions. Select apps from up to five previous nonempty sessions, then choose **Open selected**. Use **Pin this session** before closing apps to keep the current list.

If DeskRelay exits unexpectedly, the recovered session keeps the last saved app list. Interrupted monitoring appears in history. Commands and countdowns do not restart automatically.

In **Settings**, you can enable startup at sign-in, automatic restore and tray behavior. Move DeskRelay to a permanent location before enabling startup. Reopening documents and browser tabs depends on each app’s own settings.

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

### Choose a final action

Choose a notification, screen lock, sleep or shutdown. **View details** shows every job, command and working directory. To apply a real action, turn off **Test mode**. For lock, sleep and shutdown, select **Review and start** and verify the action and delay before confirming. **Go back** lets you edit the selection before any command starts.

![Confirmation dialog showing a 30-second shutdown delay and the selected processes](docs/en/action-confirmation.png)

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

## Platform support

| Platform | Workspace and media support |
| --- | --- |
| Linux X11 | Window discovery uses `wmctrl`. Launching apps uses `gio`. DeskRelay can detect VS Code and Nemo folders. Media players must report duration and position over MPRIS. |
| Linux Wayland | Use **My list** for manual selection and automatic restore. Automatic window discovery is disabled. |
| Windows | Win32 window discovery and Windows media sessions. Ambiguous sessions from the same app are disabled. A verified stop at the endpoint must follow observed progress. A pause or a disappearing session does not establish completion. Media support requires Python 3.11 or newer when running from source. |
| macOS | AppKit window discovery and saved files in QuickTime Player. Enable QuickTime tracking in **Media** each session. Some features require Automation or Accessibility permission. |

Select a playing item in **Media** or **All jobs**. Start with `--media` to open the media tab directly. When available, the row shows playback progress and estimated time remaining.

On Linux, looped tracks and players missing timing data may still appear. Without a playback session, DeskRelay can use X11 window titles to find YouTube and `pactl` to detect browser audio. Audio may come from another tab. Rows without a verifiable end are disabled. Hover over the status for details.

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
python -m PyInstaller --noconfirm --windowed --name DeskRelay --paths src launch.py
```

For a per-user Linux install, quit the old version and run `python3 packaging/install_user.py --shortcuts` after building. Use this method separately from DEB or RPM installations. The installer places the bundle in `~/.local/share/deskrelay-desktop/current`, preserves the startup preference, backs up legacy entries and creates one local launcher at `shortcuts/DeskRelay.desktop`.

The [build workflow](.github/workflows/build.yml) prepares Windows x64, Intel and Apple silicon macOS, and Linux x86-64 packages. It stores test artifacts without publishing releases. The smoke test opens all four pages with a temporary profile and does not request a power action.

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
3. The workflow reads the beta version from `pyproject.toml`, checks all six files, writes checksums and creates a draft prerelease. You can also push a matching tag such as `v2.0.0b1` on a tested commit.
4. Review the target commit, installation warnings and assets in **Releases**. Publication is manual.
