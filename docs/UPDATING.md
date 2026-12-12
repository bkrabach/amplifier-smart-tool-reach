# Update Amplifier Reach

## By itself

A packaged installation keeps itself current. While the helper runs it reads the
newest release's checksum list from the project's public download address, every
hour unless the person chooses otherwise. That is one small file; it needs no
GitHub API, no account and no model. When the list names a newer version and no
assistant has worked for a minute, the helper:

1. downloads the package for its system and checks it against the checksum list.
   On macOS the new application must also be validly signed by the developer of
   the installed one and notarized;
2. unpacks it in its state folder and runs it once to see that it reports the
   version it was published as;
3. ends. The new version's program sets the installed folder aside, puts the new
   one in its place and starts it the way a quiet start does, with the same state,
   links, settings, port and remote access;
4. if the new helper does not answer within a minute and a half, puts the folder
   that was set aside back and starts that again;
5. as the new version, stages the companion's files and reloads the companion in
   the Edge profiles that are connected.

Work is every call that looks at or changes something on the computer, however
short, and a program that an assistant started in the background while it runs.
Asking the helper about itself, as the control panel does, is not work. If an
assistant begins to work while the package is being downloaded, the helper
keeps the checked package and waits for a quiet minute again before it ends.

The folder that was set aside stays beside the installed one as
`<name>.rollback-<version>`; only the latest is kept. The control panel's **This
computer** card shows the version, what the last check found and what stopped an
update. There the person can press **Update now**, switch **Update
automatically** off, and choose how often to look, from every 15 minutes to once
a day. The same is available to a full-computer caller as `update.status`,
`update.check`, `update.settings` and `update.install`.

An installation from source, or one in a folder its account cannot write, does
not replace itself: its status says why, and it is updated the way it was
installed. On Windows and Linux the download is checked against the release's
checksum list only, which shows that it is the file the release holds; the
packages for those systems are not signed.

## By hand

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
