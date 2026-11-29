# Update or roll back Reach

Downloaded apps are updated manually. Get the new package for your platform from
[GitHub Releases](https://github.com/bkrabach/amplifier-smart-tool-reach/releases).
Keep your current installation until the replacement works.

## Keep your settings

Reach keeps device identity, saved connections, certificates, operation receipts,
and Stop state outside the app folder:

| Platform | Default state folder |
| --- | --- |
| Windows | `%LOCALAPPDATA%\Reach` |
| macOS | `~/Library/Application Support/Reach` |
| Linux | `~/.local/state/reach` |

If you use `--state-dir`, `REACH_STATE_DIR`, or Linux's `XDG_STATE_HOME`, keep that
same location. Continue using the same OS account. Do not delete this folder,
move it into the downloaded app, or pair again just because you updated.

## Replace the app

1. Download the new package. Open a macOS DMG, or fully extract a Windows/Linux
   archive into a **separate folder**. An interrupted download or extraction
   leaves your existing app usable. Keep all extracted files together; the
   executable needs its accompanying files.
2. Finish or pause current work, then quit the helper. Closing its dashboard tab
   does not quit it. On Mac, use **Reach → Quit Reach** in the menu bar. In a
   terminal, use **Ctrl+C**; if you configured a service, stop that Reach service.
   An explicit **Stop** remains in force after an update until you resume it.
3. With the helper stopped, copy its state folder to a backup location. Keep the
   backup private: it contains device credentials.
4. Launch the replacement using the same state location and connection address.
   Follow the platform notes below. Check that the dashboard opens and an existing
   paired caller can still connect. Check the version with `reach --version`
   (`reach.exe --version` on Windows).
5. Update your shortcut or command wrapper if its executable path changed. Keep
   the previous app folder until you have checked the new one, then remove the
   obsolete app files. Keep the state folder.

- **Windows:** extract `reach-windows-x86_64.zip` for x64 or
  `reach-windows-arm64.zip` for ARM64 to a new folder. After quitting the old
  helper, run the new `reach.exe` and point your shortcut at it. Do not overwrite
  the executable or its supporting files while it is running.
- **macOS:** open `reach-<version>-macos-arm64.dmg` for Apple silicon or
  `reach-<version>-macos-x86_64.dmg` for Intel, using your selected release version.
  After quitting Reach, move the old `Reach.app` into a backup folder and copy the
  new one into the **same Applications location**. Eject the disk image and open the installed app. A command wrapper
  pointing to that location keeps working. macOS may ask for native access again;
  complete that setup if prompted. If updating from an earlier ZIP distribution,
  keep using your existing application and state locations.
- **Linux:** extract the matching `reach-linux-aarch64.tar.gz` or
  `reach-linux-x86_64.tar.gz` into a new folder. After quitting the old helper,
  run the extracted `reach` executable and update your wrapper or service path.
  Keep the entire extracted folder together.

## If the replacement does not work

Quit the replacement and launch the saved previous app with the same state and
connection address. Point your shortcut or wrapper back to it. Do not run both
versions against the same state folder at once.

Read the release notes before crossing versions: an older version may not support
newer state formats. If that release requires restoring the backup, stop the
helper first. Restoring a backup also rewinds later pairings, receipts, and Stop
state; reapply any needed Stop before accepting work.

Updating or rolling back does not prove an interrupted action never happened.
Inspect the target app before resending uncertain work. The 0.1.0 replacement
check covers incomplete extraction and moving the same released binary while
retaining identity, pairing, and Stop; it does not promise arbitrary older-version
compatibility.
