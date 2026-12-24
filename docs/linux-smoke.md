# Linux verification

Use an isolated desktop account. Run the following commands from the checkout with Python 3.12 and a virtual environment activated.

```sh
python -m pip install -e ".[build]"
QT_QPA_PLATFORM=offscreen python scripts/ci_tests.py
python launch.py --smoke-test
python -m PyInstaller --noconfirm --windowed --name DeskRelay --paths src launch.py
dist/DeskRelay/DeskRelay --smoke-test
bash packaging/linux.sh
```

The last step uses available packaging tools. AppImage generation needs an explicit runtime as shown in the build workflow. On a desktop run the source and bundled copies separately.

- [ ] On X11, open an editor and file manager. Check workspace capture, pinning, previous session, exclusions, and reopening an app with spaces or Unicode in its path. Verify notes and language survive a restart.
- [ ] On Wayland, check the manual app list and the workspace limitation notice. Check tray availability in your desktop environment.
- [ ] Monitor two disposable processes and a command that exits with code 7. Verify failure blocks the action. Try a successful pair in Test mode, hide the window, snooze and cancel.
- [ ] Play a local track in VLC with MPRIS, then a browser video. Check pauses, seeks, missing metadata, an early player exit and a confirmed stop. Follow the [browser checks](media.md#interactive-checks).
- [ ] Enable detailed diagnostics, use Open Logs Folder, check rotation, then disable details. Avoid sharing the user database.

## Autonomous AI continuation (Package 7)

- [ ] Confirm Package **7** is shown in the sidebar and all 5 pages open (`My workspace`, `After jobs finish`, `History`, `Settings`, `Autonomy`).
- [ ] Switch language EN ↔ TR and verify the **Autonomy** page and **AI memory** dialog translate cleanly.
- [ ] In **Autonomy**, verify background runner status (`systemd --user`, `Linger`, `X11`/`Wayland`, desktop availability) reports accurately without errors.
- [ ] Create a scoped `read_only` agent grant, test `DeskRelay --autonomy status` with `DESKRELAY_AGENT_TOKEN`, then revoke it and confirm exit code `2`.
- [ ] Run an MCP stdio handshake: `printf '{"jsonrpc":"2.0","id":1,"method":"ping"}\n' | ./dist/DeskRelay/DeskRelay --mcp`.
- [ ] Verify **Emergency stop** immediately blocks new autonomous runs and **Test mode** prevents real power actions and boot continuation scheduling.
- [ ] Only on a dedicated test machine after saving all work: test Automatic Mode across a real reboot/sign-in and confirm single execution in **Autonomy** and **History**.
