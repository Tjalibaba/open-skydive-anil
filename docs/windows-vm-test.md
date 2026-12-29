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

**LIVE TESTING IS BLOCKED until controlled Windows validation and the relevant
T10/T11 network/resource prerequisites from the review plan have passed.**
This PR does not implement proxy isolation or total model-stream limits.
Fake providers remain prohibited in live mode, so the live CLI example below
requires a real model (local or remote). Do not run it as the next step after
an offline preview. A low API spending cap does not replace response/queue limits.
General action-policy work can be deferred only for this text-only profile;
tests must continue proving that keys, clicks and app management are refused.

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
change can leave a partial insertion in the test document. The backend addresses
the bound editor rather than the foreground app; identity checks and delivery
are separate calls, so they do not provide an atomic guarantee against handle
reuse. Use only an expendable document in a known Notepad process.

The editor is append-only for this test. Before every chunk, its exact text must
match the previously verified text and its selection must be collapsed at the
end. After every chunk, the exact text and caret position are read back. Reads
and the total test document are limited to 16,384 UTF-16 units, and each native
message uses the existing 250 ms timeout. Wrong or partial text, read failures,
changed selection, changed document or timeout ends the session and latches the
target as failed. No automatic retry is permitted: a timed-out message may
already have changed the document. Start a new session with a new blank test
document after examining any partial output. Do not change tabs or edit the
document manually during the task.

Console prompts and planner output escape invisible formatting and terminal
control characters before display; literal backslashes are escaped too. The
command column in the per-action timing table uses the same escaping for both
`run` and `replay`, before clipping its display to the column width. Table row
separators remain real newlines; model-supplied line breaks are displayed as
escape sequences. Timing records and the underlying JSONL log are unchanged.
The command column is a shortened display, not the full approval prompt. The
Notepad test additionally refuses format/control characters, surrogates and
line separators. Ordinary printable text and emoji remain supported.

**Esc twice** still stops the session. Input-hook failures and `--no-tap`
remain blockers. An unexpected hook-thread return or failure triggers the
kill-switch; thread liveness is checked before insertion and during chunk
verification. Expected shutdown is tracked separately. Pending Windows console
approval also observes the kill-switch and denies promptly (50 ms polling,
apart from scheduling delay); a late Y is not reused by a later prompt.
An already in-flight native message can leave partial text before stop is seen.
Windows CLI `--yes-live` and `--no-confirm` are rejected;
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

Thread liveness does not prove that Windows still delivers hook callbacks:
Windows can silently remove a slow low-level hook. This PR does not detect or
repair silent callback removal. Before any permitted live text test, run the
Windows hook tests, then a separate controlled stop trial with a waiting
confirmation and another window focused. Press Esc twice and check that the
session exits; a late Y must not insert text. Repeat the stop check when changing
the Notepad/Windows version or test setup. A passed trial is evidence at that
time, not a guarantee for the rest of the session.

The tests use fake providers, synthetic frames, mocked Win32 APIs and inert
message sinks. They cover CLI-to-gate wiring, denied/approved insertions,
target replacement, focus changes between chunks, kill-switch handling and
the voice shortcut path, unexpected/expected monitor shutdown, stop during
confirmation, escaped prompt display, exact text/caret verification, native
identity failures and refusal to retry after an uncertain write. They never
call real `SendInput` or change Windows
security settings. Actual Notepad compatibility, Windows hooks and the
PowerShell launcher still need controlled Windows validation. Keep this PR
under review before proceeding to later hardening steps.
