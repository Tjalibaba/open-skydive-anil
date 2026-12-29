# Windows VM test branch: explicit approvals and text-only Notepad input

This branch implements the first Windows hardening step from the security
review of commit `6bfd3c2`. General Windows CLI `--live` input is deliberately
restricted to a selected Notepad process. It does not resolve the remaining
Daybreak findings or authorize testing with private accounts and data.

## Default preview

```powershell
.\scripts\voice-control.ps1
```

The default is an offline `fake:demo` dry run, without microphone access,
speech-model downloads, account sign-in or input injection. It previews a
scripted task rather than transcribing your voice. Dry runs with a real model
can still transmit screen images and context.

## Text-only live test, after review

Use a disposable VM as a standard user, with a snapshot, test data and host
sharing disabled. First open a blank Notepad document yourself, then identify
its process in PowerShell:

```powershell
Get-Process notepad | Select-Object Id, Path
```

Use that process ID (replace `1234` below). Select a model and configure its
limited test API key yourself; `YOUR_MODEL` is a placeholder.

```powershell
.\.venv\Scripts\python.exe -m openskydive.cli run `
    --provider openrouter:YOUR_MODEL --decider local `
    --live --notepad-test-pid 1234 --confirm-every-action `
    --text 'Type hello in the test document'
```

Type `live` at the startup prompt. Before each insertion, press **Y** at the
console approval prompt, then focus the selected Notepad editor within ten
seconds. Any other answer, missing terminal, timeout or failed target check
denies the action. Check the executable path printed by the CLI before the
first approval. The target is selected by OS process identity and creation
time, not by a window title or model-supplied app name; the CLI does not
verify the executable's publisher signature.

The process must have exactly one identifiable blank Notepad editor at
binding time. Unsupported Notepad versions or controls fail closed. A
different process lifetime, window or focused editor is refused. Only
single-line plain-text insertion is allowed: no clicks, global keys, app
launches, terminal input or changes to system settings. Text is addressed
directly to the bound edit control rather than sent as global keystrokes.
Target and focus checks run again for every text chunk. A mid-action focus
change can leave a partial insertion in the test document; it never causes
the remaining text to be sent as input to another foreground app.

**Esc twice** still stops the session. Input-hook failures and `--no-tap`
remain blockers. Windows CLI `--yes-live` and `--no-confirm` are rejected;
trusted configuration cannot turn off per-action approval in this live
test. Do not add a remote control bridge to work around an unsupported
Notepad version. The native Rust client's Drive refusal and automatic denial
of confirmation requests are unchanged.

## Voice testing is a later, explicit step

After the text path and stop controls have been checked in the VM:

```powershell
.\scripts\voice-control.ps1 -Live -NotepadProcessId 1234 -Provider openrouter:YOUR_MODEL
```

This may download the local speech model on first use and needs the Windows
voice dependencies. It retains the startup prompt and all per-action
approvals. The fast voice path also uses the guarded executor; it cannot
bypass target checks through direct blank-editor writes. App-opening voice
requests are denied rather than launching or switching to another app.

## General confirmation setting

`--confirm-every-action` is available to the CLI on other platforms too. A
trusted user config or explicit `--config` file can set:

```toml
confirm_every_action = true
```

It takes precedence over disabled risk-based confirmations. A working-directory
`openskydive.toml` cannot override this setting. Wire clients cannot weaken
an enabled trusted setting. This is an approval policy, not a transport,
privacy or resource-limit fix.

## Verification and limits

The tests use fake providers, synthetic frames, mocked Win32 APIs and inert
message sinks. They cover CLI-to-gate wiring, denied/approved insertions,
target replacement, focus changes between chunks, kill-switch handling and
the voice shortcut path. They never call real `SendInput` or change Windows
security settings. Actual Notepad compatibility, Windows hooks and the
PowerShell launcher still need controlled Windows validation. Keep this PR
under review before proceeding to later hardening steps.
