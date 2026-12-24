# Run project tests once after a restart

DeskRelay can wait for an agent to submit the next command while a job is running. The current job must succeed before the machine can restart. After sign-in the command runs as the same user. A chat session only resumes if the program you choose explicitly supports that.

## Try the workflow without restarting

From the DeskRelay repository, use the Python environment set up in [Development](../README.md#development).

```sh
python -m unittest tests.test_restart_flow -v
```

This creates a temporary database and downloads a small data file from a server on the same machine. A separate process submits the verification command. The tests simulate the power request and two sign-ins. They leave your normal DeskRelay profile and startup settings alone.

| Scenario | Expected outcome |
| --- | --- |
| Valid download and saved command | One restart request, one successful check |
| Unexpected file contents and a new command | Wait for approval, record the failed check once |
| Command accepted before the download returns HTTP 404 | Cancel the restart and discard the command |
| Test mode | Finish the download and skip the restart and check |

## Set up a real run

1. Open **Settings** and enable **Start DeskRelay when I sign in**.
2. In **After jobs finish → Command**, choose a download tool that returns an error on failure. For example, replace the URL below with a trusted data file and choose an empty working folder. Never execute the download as a test.
   ```text
   curl --fail --location --output sample.bin https://example.org/sample.bin
   ```
3. Choose **Restart → Run at sign-in… → Run once**. Pick a trusted project folder and enter the absolute path to its test runner. A Python project might use `"/path/to/project/.venv/bin/python" -m unittest discover -s tests` or `"C:\project\.venv\Scripts\python.exe" -m unittest discover -s tests`. Check that the tests actually verify the file you downloaded. Configure your runner to save a report if you need details.
4. To let an agent select this command later, enter the name `verify` and click **Approve and save by name**. Then choose **Wait for a command during this run** and click **Apply**. If you want the fixed check every time you manually select it, simply choose the saved name and apply it directly for this run.
5. Save your work. Leave enough countdown time to cancel. Disable **Test mode** only when ready for a real restart. Review the selected jobs, action and approved commands before starting.
6. In wait mode, send the request below from the same user account while DeskRelay is monitoring. The countdown waits for both successful completion and an accepted command. By default a new command needs your approval on screen.
7. Sign in after the restart. Keep DeskRelay open until **History** shows the result. The approved name stays available, but a new run requires a new selection. Use **Revoke approval** to remove the name.

## Delegate one command to a trusted tool

**Settings → AI full access · one run** is off by default. Enabling it lets one tool submit a new sign-in command under your user account without a second prompt. The command can access files and programs available to your account. DeskRelay does not grant administrator rights or change the AI tool’s own sandbox.

1. Turn on the switch. Add the agent under **Command** alongside any other work. Select **Restart → Run at sign-in… → Wait for a command during this run**.
2. In the review, check the numbered job list. Under **Tool with full access**, choose the matching number for the agent you trust. Select **Start with full access**. Test mode skips this handoff.
3. DeskRelay passes a temporary key to that command through the environment variable `DESKRELAY_RUN_KEY`. Its child processes can inherit the key. Run `DeskRelay --request-after-restart python -m unittest discover` from the agent's project directory. The CLI reads the key automatically. Keep it out of arguments, saved commands, logs and chat messages.
4. All monitored jobs must still succeed. After sign-in, DeskRelay tries the submitted command once. Monitoring cancellation or failure discards the grant. The switch resets when monitoring ends or DeskRelay exits.

For a tool you launch separately, select **I’ll transfer the key myself**. While waiting, choose **Copy key**. Set it only in the trusted tool’s temporary environment. Clipboard history or synchronization can retain the key. Prefer the automatic method.

The first submission fills the single slot. A new command without a matching key still requires your approval. Saved names remain usable under the normal approval rules. A local process with write access to your account’s files can modify those files, so only use trusted software. A key does not isolate applications that share your account.

## Give a local agent a limited task

> While DeskRelay is waiting for a command, submit the approved name `verify` once using the installed DeskRelay executable. Report the exit code. Do not issue a restart yourself, retry automatically, edit the saved command or change startup settings.

For a Linux per-user bundle, use the following command.

```sh
"$HOME/.local/share/deskrelay-desktop/current/DeskRelay" --after-restart verify
```

For a Windows per-user installation, use PowerShell and wait for the GUI process to report its exit code.

```powershell
$exe = Join-Path $env:LOCALAPPDATA 'Programs\DeskRelay\DeskRelay.exe'
$request = Start-Process -FilePath $exe -ArgumentList '--after-restart','verify' -Wait -PassThru
$request.ExitCode
```

The examples assume the default per-user paths. For another installation, use the executable targeted by your shortcut. Exit code 0 means submitted. Code 2 means rejected. An accepted submission does not prove that a restart or test succeeded.

For a new command with the default approval prompt, use `--request-after-restart` followed by the executable and arguments from the intended project directory. Review the full path, arguments and working directory in DeskRelay. Do not include secrets. A saved name fixes the command and directory, but scripts and project files can change. Only approve trusted workspaces. Any local process running under the same account can submit a name during the waiting period.

## Let the agent that finished a job propose its own return command

The tool that owns the session supplies its own executable, arguments and session ID. DeskRelay does not pick a provider from the agent label or interpret project notes. A tool that only opens its editor without a session or a new instruction may remain idle.

1. From the project folder, prepare a [checkpoint](../README.md#resume-a-project-with-ai-memory) with the tool name in `agent`, the session identifier in `reference`, and the actual progress and next steps. Keep passwords, tokens and private prompts out of command arguments.
2. The agent saves that checkpoint and appends its own noninteractive resume invocation. For example, replace the placeholder program and arguments with the ones the tool actually supports.

   ```sh
   DeskRelay --save-context checkpoint.json --resume-with /path/to/agent resume session-42
   ```

   Pass the program and each argument separately. Use an executable that can run without a terminal, with a full path ending in `.exe` on Windows. The proposed command is stored locally in this revision and visible in **AI memory**. Saving it never schedules a launch. An edit creates a new revision without the old command.

3. Choose one way to approve it.

   - **From a saved checkpoint** enable automatic startup, open **AI memory**, select the latest entry and choose **Add check to job list**. Use one checkpoint, choose **Shut down** or **Restart**, and leave any other sign-in command unselected. For a real run, turn off Test mode and review the executable, arguments and folder. Tick **Run this command once as my user at sign-in after the next boot** only if you trust them. Leaving it unchecked runs the check without scheduling the agent.
   - **During an active restart monitor** choose **Wait for a command during this run** before monitoring. From the same project folder, the agent submits `DeskRelay --request-context-resume 42`, replacing 42 with the checkpoint ID returned by the save. GUI-only tools can obtain it from `DeskRelay --read-context . new-file.json`. This uses the existing approval prompt or the [one-run grant](#delegate-one-command-to-a-trusted-tool). An outdated ID or a second submission is rejected. The agent label is informational. Only give the grant to a trusted process.

4. At the next automatic sign-in DeskRelay checks the project and revision again. It consumes the pending request before launch, runs in the project directory without shell expansion, and supplies `DESKRELAY_PROJECT` and `DESKRELAY_CONTEXT_ID`. The returning tool can read the latest checkpoint and check its ID before proceeding. It must support resuming the intended session itself. No API key or permission grant is supplied by DeskRelay at sign-in.

A restart must lead to a new boot within ten minutes. After shutdown the new boot can occur within seven days. A manual DeskRelay launch first, an unchanged boot ID, a deleted or superseded checkpoint, a failed power request or a failed launch prevents a retry. A system using hybrid shutdown may retain the old boot identity. See **History** for the result.

### Instructions for the agent finishing the job

> Save your progress and next step in the project checkpoint. If you can resume this exact conversation noninteractively, supply your executable, explicit session ID and a continuation prompt with `--resume-with`. Verify the saved ID and arguments. Do not guess the session or select the most recent session globally. If you cannot identify it, save notes only and report what is missing. Request the checkpoint ID only if I have armed the wait mode for this job. Do not change my permissions or power settings.

For example, these are alternative invocations for tools with compatible command-line interfaces. Use only the one matching the current tool. Set `SESSION_ID` to its actual session ID first. Confirm the project and the prompt are appropriate for that session. Each example saves a proposal without scheduling it.

```sh
DeskRelay --save-context checkpoint.json --resume-with codex exec resume "${SESSION_ID:?}" "Read the DeskRelay checkpoint for this folder, verify its ID against DESKRELAY_CONTEXT_ID and continue the agreed task."
```

```sh
DeskRelay --save-context checkpoint.json --resume-with claude --print --resume "${SESSION_ID:?}" "Read the DeskRelay checkpoint for this folder, verify its ID against DESKRELAY_CONTEXT_ID and continue the agreed task."
```

Make sure the returning tool can find DeskRelay at sign-in, for example by including its absolute path in the prompt. The tool must already have access to the saved session and a working login. Check the tool's local help for its syntax. A successful process launch alone does not establish that an agent completed the task.
