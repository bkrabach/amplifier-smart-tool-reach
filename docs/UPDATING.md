# Update Amplifier Reach

Get the new package from [GitHub Releases](https://github.com/bkrabach/amplifier-smart-tool-reach/releases).
Keep the current app until the replacement works. Download/extract into a separate
folder; do not overwrite a running executable or its supporting files.

1. Finish current work and quit the helper. Closing the dashboard does not quit it.
   On macOS use the menu bar's Quit command; for a foreground server use Ctrl+C.
2. Back up its state folder privately while the helper is stopped. It contains
   credentials, identity, connections, receipts, retained evidence and model settings.
3. Launch the replacement with the same OS account, state and connection address.
   Verify its version and an actual operation through an existing paired caller.
4. Update shortcuts/MCP executable paths if needed. Refresh the staged companion
   with `setup extension`, then reload it in each installed browser profile and
   verify its handshake. Retained evidence remains in private state.
5. Remove obsolete app files after verification; keep required state and rollback
   evidence. Do not run two helpers against the same state at once.

The current default folders are `~/Library/Application Support/Amplifier Reach`
on macOS, `%LOCALAPPDATA%\Amplifier Reach` on Windows and
`${XDG_STATE_HOME:-~/.local/state}/amplifier-reach` on Linux. Existing installations
continue using their legacy state folder when it is present. `--state-dir` or
`AMPLIFIER_REACH_STATE_DIR` selects an explicit location. Pairings do not need to
be recreated solely because the visible product name changed.

macOS DMGs contain **Amplifier Reach.app**. Copy it to the intended Applications
folder, eject the image, and open the installed app. Stable signing/bundle identity
preserves native grants where the OS allows it. If the OS requests a grant again,
use the app's setup flow. Windows/Linux archives must remain complete.

## Python callers

Use `from amplifier_reach import AmplifierReach` instead of the former
`from reach import Reach`. The distribution remains `amplifier-smart-tool-reach`.
The preferred command is `amplifier-reach`; the `reach` command and legacy MCP tool
names remain aliases for existing callers.

## Interruption and rollback

This release changes Stop to interruption: it cancels current/queued work but
creates no persistent lock. A fresh attempt can proceed after idle and observation.
Old work references remain invalid. Previously persisted Stop records do not
block new work after upgrading. Reconnecting never revives cancelled input.

Upgrading from 0.1.x to 0.2 migrates the database automatically while retaining
identity and pairings. **The old app alone is not a rollback:** 0.1.3 cannot write
the updated database. Keep the matching state backup made before the first 0.2
launch, with all helpers stopped.

Before restoring an older app and its matching backup, stop the helper, preserve
the newer state, and inspect work completed since the backup. Restoration rewinds
later pairings and receipts; never overwrite a live database or discard newer
work without reconciling it. A downgrade also restores that version's behavior,
including older Stop semantics. Inspect actual app state before replaying
interrupted or uncertain effects; a restart is not proof they never ran.
