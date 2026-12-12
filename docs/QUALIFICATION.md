# Qualification

## Release 0.6.2

[Amplifier Reach 0.6.2](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.6.2)
was published from `c4a4e75beda25c3c8ebae4adbb3c23c8c98aa186`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.6.2/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.6.2/SHA256SUMS.txt)
record the final artifacts and what was run on them.

What changed:

- An update that installs by itself waits until no assistant has worked for a
  minute, counted from the last call that looked at or changed something on
  the computer. Up to 0.6.1 the helper asked every 30 seconds whether work was
  in progress at that moment. Short calls with pauses between them were mostly
  not seen, as the first update from the real release address showed (recorded
  under 0.6.1). Asking the helper about itself is not work. When work begins
  while the package is being downloaded, the helper keeps the checked package
  and waits for a quiet minute again; `update.status` has one more state for
  that, `waiting`. **Update now** in the panel still installs at once.
- On Windows the helper reads Edge's profile list as UTF-8, which is how Edge
  writes it, and reads it again when Edge is just replacing the file. Before,
  a profile name with letters outside ASCII came out garbled or made the whole
  list unreadable, and then the panel offered no Edge profile to set up.
- When an install finds nothing newer after all, the update state returns to
  `idle`. It used to stay at `downloading` until the helper was started again.
- The update trial in the build jobs updates each package twice: left to
  itself while it is asked for short work, and then asked for. The package
  check lists Edge profiles named outside ASCII from a stand-in for Edge's
  folder.

Nothing else in the API changed. The companion's code is that of 0.6.0. Its
version is new, so an installation that updates reloads it in each connected
profile.

What was run before publication:

- All six native CI builds passed at the first attempt on the
  [final source](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/48936586327):
  Linux, Windows and macOS on x64 and ARM64. Both Mac architectures were signed
  and notarized. The apps extracted from the ZIPs and both DMGs passed
  signature, Gatekeeper and notarization-ticket checks.
- In that run each Linux and Windows package was started as if it were an
  older version, with a local stand-in for the release address that offered
  the same package, and updated itself twice. First it was left to update by
  itself while a caller asked it for a short file listing every 15 seconds for
  105 seconds. No update began in that time. It began 66.8 seconds after the
  last listing on Linux ARM64, 67.5 on Linux x64, 69.7 on Windows ARM64 and
  68.8 on Windows x64. Then it was asked to install a moment after another
  listing, and had replaced itself after 5.0, 5.5, 12.5 and 11.5 seconds.
- The same trial was run against the published 0.6.1 package for Linux ARM64
  as a control. It fails there, as it should: that helper updates itself while
  the listings are still going on.
- Each Linux and Windows package listed three Edge profiles whose names have
  letters outside ASCII, one of them with an emoji, from a stand-in for Edge's
  folder written as Edge writes it. The packaged Windows program also set up
  Edge for real, as described under 0.5.0, in 11.6 seconds on x64 and 33.9 on
  ARM64.
- The release's own packages then reached three machines the way they reach
  everyone: the installed 0.6.1 updated itself. On an Apple silicon Mac, a
  Windows 11 x64 machine and a workstation running Ubuntu 26.04 desktop, the
  installed 0.6.1 was pointed at a stand-in release address on the same machine
  that offered this release's package, and left alone. Each replaced itself and
  answered again, the Mac and the workstation after about 81 seconds and the
  Windows machine after about 114, with the same identity and links. On the
  Windows machine the exchange waited two seconds for the installed folder and
  carried on.
- These were the first updates with an earlier way back already in place. Each
  machine kept 0.6.1 beside the program as the way back and removed the 0.6.0
  copy that the update before had left there.
- The helper then reloaded the companion in both connected Edge profiles on
  the Mac and in the one on the Windows machine, and they reported 0.6.2. On
  the Windows machine this is the reload with a release's own package that the
  evidence of 0.6.1 had not seen.
- Through the existing paired caller, run one after another, each of the three
  machines then passed information, file and process checks (21 on the Mac and
  on Windows, 20 on the workstation), background jobs, the boot identity,
  `wait` and `diagnose` (21), MCP (20), a separate browser (32), and CDP
  attach, scoped links, handoff, activity yield and interruption (18). The
  listener check passed on each (10). On each machine itself the connect check
  (18) and the check of what 0.6.0 added (16) passed. The Mac also passed the
  cleanup check with the installed app's own runner (9), and the workstation
  the private desktop check (30).
- The wait was tried on those machines as well. The build jobs' trial passed
  with a private copy of the release's package on the Windows machine and on
  the workstation: the update began 78.8 and 66.2 seconds after the last
  listing. On the Mac and the workstation the installed 0.6.2 itself was
  started as if it were an older version and asked for the same short work.
  No update began during it, and the update began 95 and 64 seconds after the
  last piece.
- The Linux ARM64 package and the wheel each ran with the helper started in a C
  locale: information, file and process checks (20), background jobs, the boot
  identity, `wait` and `diagnose` (21), the connect check (18), what 0.6.0
  added (16), a separate browser (32), a private desktop (30) and MCP over
  stdio. The package also passed the cleanup check (9), the listener check
  (10), recovered a running job after its helper was killed (8), and passed
  the build jobs' update trial: by itself 66.1 seconds after the last listing,
  asked for in 3.5 seconds. The wheel rebuilt from the source package is
  identical.
- A copy of the published 0.6.1 package for Linux ARM64 was pointed at a
  stand-in that served this release's real checksum list and package. It took
  0.6.2 by itself in about 83 seconds.
- The Linux ARM64 package passed the restart and sign-in check described under
  0.5.0 in a new disposable virtual machine, and the listener check from an
  outside caller there (10).

Not covered by this release's evidence:

- Work that begins while the package is being downloaded was tried in the
  tests only, with stand-ins for the download and the exchange.
- No person's own Edge profile with a name outside ASCII was read. The check
  stands in for Edge's folder, and it does not run on macOS, where the helper
  cannot read Edge's folders.
- The wait was not tried on the installed helper of the Windows machine, only
  with a private copy of the package there.
- The installed version decides when its update begins. An installation of
  0.6.0 or 0.6.1 therefore takes this release by the older rule, and the wait
  for a real quiet minute holds from the update after this one.
- A caller that only reads, but does so in a loop, counts as working. An
  update then waits until it pauses for a minute or a person presses
  **Update now**.
- Windows and Linux packages are not signed. An update is checked against the
  release's checksum list, which shows it is the file the release holds.
- Native control, the existing Edge profile suite and Edge setup were not run
  on a device. Edge setup's real runs are those of the Windows build jobs.
- The Intel Mac app was signed, notarized and inspected but not run on Intel
  hardware, and no Windows ARM64 machine ran the package outside CI.
- No real sign-in was observed for this release.
- An installation that is only used as a caller, with no helper running, does
  not look for releases.

After publication, all 13 assets were downloaded anonymously and matched the
staged hashes and checksum manifest, so the published packages are
byte-identical to the ones exercised above. The address that the update check
reads served this release's checksum list at the first read, 23 seconds after
the release was marked as latest; for 0.6.1 that had taken more than a minute.
The helpers on the Mac and the workstation read it three minutes after
publication and reported 0.6.2 as the newest release and as their own. The
first Windows machine was asleep or switched off at publication and was not
read. It runs the same files.

An update from the real release address followed. The second Windows 11 x64
machine, which ran the published 0.6.1 and had been left alone, looked at the
release address on its own hourly schedule fifteen minutes after publication,
found 0.6.2, downloaded the package and replaced itself. The new helper had
started fifteen seconds after that look; a caller that asked every five
seconds was without an answer for about eleven seconds. Afterwards identity,
links, the program path and the sign-in entry were the same, 0.6.1 stood
beside the program as the way back, the 0.6.0 copy from the update before was
gone, and the update's log records no wait for a held folder. The helper then
reloaded the companion in the connected Edge profile, which reported 0.6.2
about a quarter of a minute after the new helper's start.

No work was in progress on that machine before this update, and its timing was
that of the installed 0.6.1, so it says nothing about the new wait. The wait is
covered by the trials above.

## Release 0.6.1

[Amplifier Reach 0.6.1](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.6.1)
was published from `ac6aab1a21dce77935422d440a59dc0c7f09e18c`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.6.1/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.6.1/SHA256SUMS.txt)
record the final artifacts and what was run on them. It is the first release
that an installation of the release before it installs by itself.

What changed:

- The control panel is one narrower column with less to read. The status bar
  shows a dot for the state, one short line, and Interrupt beside the line that
  says who is working. Each assistant and each Edge profile is a name with one
  quiet line under it. **This computer** has one row for updates and, on a Mac,
  one for Mac access. The version and its build stand in the footer.
- Connecting an Edge profile by hand is three numbered steps that fit the
  system. On a Mac the third says how to type a folder into the folder window.
  The steps close once the profile connects.
- A connected Edge profile shows its account under its name, where its name is
  not the account itself.
- A failed update check is said more briefly and no longer guesses that the
  computer is offline.
- The description of `browser.extension.load` says that Edge brings back a
  profile's previous windows when the profile was not open.
- On Windows an update waits while Windows holds a program folder. When the new
  version cannot be moved in, the version that ran is renamed back, or copied
  back when renaming stays refused, and started again. The incident behind this
  is recorded below.

Nothing in the API changed. The companion's code is that of 0.6.0. Its version
is new, so an installation that updates reloads it in each connected profile.

What was run before publication:

- All six native CI builds passed at the first attempt on the
  [final source](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/48900032531):
  Linux, Windows and macOS on x64 and ARM64. Both Mac architectures were signed
  and notarized. The apps extracted from the ZIPs and both DMGs passed
  signature, Gatekeeper and notarization-ticket checks.
- In that run every built package read the real release address. Each Linux and
  Windows package was then started as if it were an older version, with a local
  stand-in for the release address that offered the same package, and replaced
  itself: 5.0 seconds on Linux x64, 4.5 on Linux ARM64, 12.0 on Windows x64 and
  11.5 on Windows ARM64. The packaged Windows program also set up Edge for
  real, as described under 0.5.0, in 18.9 seconds on x64 and 38.8 on ARM64.
- The release's own packages then reached three machines the way they reach
  everyone: the installed 0.6.0 updated itself. On an Apple silicon Mac, a
  Windows 11 x64 machine and a workstation running Ubuntu 26.04 desktop, the
  installed 0.6.0 was pointed at a stand-in release address on the same machine
  that offered this release's package, and left alone. Each replaced itself and
  answered again, the Mac and the workstation after about 81 seconds and the
  Windows machine after about 108, with the same identity and links and with
  0.6.0 set aside as the way back. The Mac's application checked the new
  application's signature and notarization first, and the macOS grants and the
  sign-in entry carried over.
- On the Mac the helper then reloaded the companion in both connected Edge
  profiles, and they reported 0.6.1. This is the reload after an update that
  the evidence of 0.6.0 had not seen.
- Through the existing paired caller, run one after another, each of the three
  machines then passed information, file and process checks (21 on the Mac and
  on Windows, 20 on the workstation), background jobs, the boot identity,
  `wait` and `diagnose` (21), MCP (20), a separate browser (32), and CDP
  attach, scoped links, handoff, activity yield and interruption (18). The
  listener check passed on each (10). On each machine itself the connect check
  (18) and the check of what 0.6.0 added (16) passed. The Mac also passed the
  cleanup check with the installed app's own runner (9), and the workstation
  the private desktop check (30).
- The Linux ARM64 package and the wheel each ran with the helper started in a C
  locale: information, file and process checks (20), background jobs, the boot
  identity, `wait` and `diagnose` (21), the connect check (18), what 0.6.0
  added (16), a separate browser (32), a private desktop (30) and MCP over
  stdio. The package also passed the cleanup check (9), the listener check
  (10), recovered a running job after its helper was killed (8), and replaced
  itself against a stand-in release address in 3.5 seconds. The wheel rebuilt
  from the source package is identical.
- The Linux ARM64 package passed the restart and sign-in check described under
  0.5.0 in a new disposable virtual machine, and the listener check from an
  outside caller there (10).

An update that stopped halfway, before publication:

- The first build of this version, which was never published, was offered to
  the Windows machine in the same way. Its update stopped halfway. Windows
  refuses to rename a folder while a file in it is open, and right after the
  new version is copied a virus scanner or the search index has its files open.
  The update did not wait at that step, and not when it put the old folder
  back, so it ended with the program folder set aside and no helper running.
  The machine was without a helper for about eight minutes, until the old
  folder was renamed back by hand.
- The change that followed makes each such step wait, and puts the version that
  ran back by renaming or copying. Those steps run from the new version's
  program, so an installation of 0.6.0 that takes this release is covered by
  them.
- A build with the change, and then this release's package, each completed the
  update on that machine. Both times the exchange waited two seconds for the
  installed folder and carried on.

Not covered by this release's evidence:

- The wait for a new folder that Windows holds did not occur on the machine in
  the runs that passed. It has run in the tests only, where the refusal is
  imitated. The same holds for copying the old version back.
- On the Windows machine the companion was already on this version when the
  release's package arrived, from the earlier run with the changed build, so
  the reload after an update was seen there with that build and not with the
  release's package.
- In the first run after the Mac's update, one call of the links and CDP suite
  could not reach the helper. The helper had not restarted and wrote no
  diagnostic report. The suite passed when run again; the cause is not known.
- Windows and Linux packages are not signed. An update is checked against the
  release's checksum list, which shows it is the file the release holds.
- Native control, the existing Edge profile suite and Edge setup were not run
  on a device. Edge setup's real runs are those of the Windows build jobs.
- The panel was looked at in a test browser while it was redesigned, in light
  and dark and at a narrow width, and by the browser tests on all six CI
  platforms. The release's checks did not look at it on a device's display.
- The Intel Mac app was signed, notarized and inspected but not run on Intel
  hardware, and no Windows ARM64 machine ran the package outside CI.
- No real sign-in was observed for this release.
- An installation that is only used as a caller, with no helper running, does
  not look for releases.
- On macOS the helper cannot read Edge's folders. A connected profile shows its
  account there, not the name it has in Edge.

After publication, all 13 assets were downloaded anonymously and matched the
staged hashes and checksum manifest, so the published packages are
byte-identical to the ones exercised above. The address that the update check
reads kept serving the checksum list of 0.6.0 for more than a minute after
the release was marked as latest, and then served this release's. The
helpers on the Mac, the first Windows machine and the workstation then read it
and reported 0.6.1 as the newest release and as their own.

The first update from the real release address followed. A second Windows 11
x64 machine, which ran the published 0.6.0 and had been left alone, looked at
the release address on its own hourly schedule twenty minutes after
publication, found 0.6.1, downloaded the package and replaced itself. The new
helper had started sixteen seconds after that look; a caller that asked every
five seconds got no answer once. Afterwards identity, links, the program path
and the sign-in entry were the same, 0.6.0 stood beside the program as the way
back, and the update's log records no wait for a held folder. The helper then
reloaded the companion in the connected Edge profile, which reported 0.6.1
within half a minute of the new helper's start.

That update also showed a limit of the rule that an update waits until no
assistant has worked for a minute. The helper asks every 30 seconds whether
work is in progress, so work that begins and ends between two such moments
does not postpone an update. On that machine the helper reported one piece of
work in progress about 45 seconds before the update began, and none five
seconds later; the update went ahead.

## Release 0.6.0

[Amplifier Reach 0.6.0](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.6.0)
was published from `0df58c18478bbd0a0cb35bdaec79aad3ab08594e`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.6.0/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.6.0/SHA256SUMS.txt)
record the final artifacts and what was run on them. From this release on, an
installation keeps itself current.

What is new:

- A running helper looks for a newer release at this project's public download
  address, hourly by default, and a packaged installation installs it once no
  assistant has worked for a minute. The check is one request for the release's
  checksum list: no GitHub API and no account.
- The control panel is one page, with the version in its header. A message
  appears beside the control it is about. The cards for starting a separate
  browser and for watching a window are gone; nothing in the API was removed.
- **Connect an assistant** also covers an assistant on another computer, with
  one message that says where to get Amplifier Reach and gives one command:
  `amplifier-reach connect --name NAME --to ADDRESS… --code CODE --fingerprint FP`.
- Every row of `browser.profiles` has a `name`: Edge's own name for the profile
  where the helper can find which profile holds a companion, else the account
  that the profile's browser reports.
- The extension has an icon, and the Mac menu shows its extras only while they
  apply.
- On Linux, programs started through the packaged helper use the system's
  libraries, and programs started for an X display get an X11-only environment.

What was run before publication:

- All six native CI builds passed on the
  [final source](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/48866513399):
  Linux, Windows and macOS on x64 and ARM64. The Apple silicon job was started a
  second time, because GitHub cancelled its first attempt when no runner picked
  it up; the other five passed at the first attempt. Both Mac architectures were
  signed and notarized. The apps extracted from the ZIPs and both DMGs passed
  signature, Gatekeeper and notarization-ticket checks.
- In that run every built package read the real release address. Each Linux and
  Windows package was then started as if it were an older version, with a local
  stand-in for the release address that offered the same package, and replaced
  itself: 4.5 seconds on Linux x64 and ARM64, 10.5 on Windows x64 and 12.0 on
  Windows ARM64. The new helper answered on the same state and link, and the
  folder set aside was there. On macOS a build job has a plain folder, not an
  application; there the helper says that it cannot replace itself.
- In that run the packaged Windows program also set up Edge for real, as
  described under 0.5.0, in 13.9 seconds on x64 and 32.4 on ARM64.
- Browser tests drive the panel that a helper serves, on all six CI platforms:
  the one page, messages beside their controls, the message for another
  computer, and the update block. Tests with a real browser and the real
  companion find the companion's identity in the profile's storage.
- A check of what the release adds ran on every machine named below, against
  the helper there (16 each). The panel is one page without tabs, viewer or
  browser card. The update status names the version and the defaults, the
  release address answers with the newest published version, and an interval
  longer than a day is refused. Every profile row has a name. The message for
  another computer carries where to get the program and one command;
  `connect --to` skips an address that does not answer, gives the assistant a
  link named after it and the computer it runs on, and its code works once. A
  browser-only link is refused the update methods and that message.
- The signed Apple silicon app replaced, on a Mac, an earlier signed build of
  this release that was never published; that build had replaced the published
  0.5.0 by the steps in [Update Amplifier Reach](UPDATING.md). State, pairing,
  links, the macOS grants and the sign-in entry carried over both times.
  Through the existing paired caller, run one after another, it passed
  information, file and process checks (21), background jobs, the boot
  identity, `wait` and `diagnose` (21), MCP (20), a separate browser (32) and
  CDP attach, scoped links, handoff, activity yield and interruption (18), the
  listener check (10), the cleanup check with the installed app's own runner
  (9), and the connect check on the Mac (18). The companions in two existing
  Edge profiles were reloaded through Amplifier Reach, reported the release's
  build, and were named by their accounts.
- That Mac's application was then started as if it were an older version, with
  a stand-in release address on the same Mac, and left alone. It checked the
  new application's signature and notarization, replaced itself and answered
  again after about 81 seconds, with the same identity, links and grants.
- The staged Windows x64 package replaced the published 0.5.0 on two Windows 11
  x64 machines. It was swapped into the folder each helper already ran from, so
  the program path, its firewall rules and its sign-in entry stayed the same,
  and identity and links carried over. On each, through the existing paired
  caller, the same five suites passed (21, 21, 20, 32, 18), the listener check
  passed (10), and the connect check passed on the machine (18).
- On one of those machines Edge setup then connected a profile that had no
  companion, in 37 seconds. The profile list matched the profile to its
  companion and named it as Edge names it. Edge had not been running in that
  profile, so Edge brought back the profile's previous windows, as it does
  whenever the profile starts; the operation closed only the window it had
  opened. Left alone with a stand-in release address, that machine's helper
  replaced itself after about 110 seconds, and the companion reconnected. On
  the other machine the companion in a profile that had been loaded by hand
  earlier was reloaded, reported the release's build, and was matched and named
  as Edge names it.
- The staged Linux x64 package replaced, on a workstation running Ubuntu 26.04
  desktop whose user has a remote Wayland session, an earlier build of this
  release that was never published; that build had replaced the published
  0.5.0. Through a paired caller the five suites passed (20, 21, 20, 32, 18)
  and the listener check passed (10). On the machine the connect check passed
  (18), and the private desktop check passed (30): a browser window opened
  inside the private desktop although the helper runs under Wayland, and
  programs started through the helper loaded the system's libraries. Left alone
  with a stand-in release address, the helper replaced itself after about 81
  seconds.
- The Linux ARM64 package and the wheel each ran with the helper started in a C
  locale: information, file and process checks (20), background jobs, the boot
  identity, `wait` and `diagnose` (21), the connect check (18), a separate
  browser (32), a private desktop (30) and MCP over stdio. The package also
  passed the cleanup check (9), the listener check (10), recovered a running
  job after its helper was killed (8), and replaced itself against a stand-in
  release address in 3.5 seconds. The wheel ran with the locked dependencies,
  and the wheel rebuilt from the source package is identical.
- The Linux ARM64 package passed the restart and sign-in check described under
  0.5.0 in a new disposable virtual machine, and the listener check from an
  outside caller there (10).
- The Windows ZIPs hold exactly the files of the final CI packages, and the
  companion files inside them are byte for byte those of the companion ZIP.
- A 0.6.0 caller was answered by a 0.5.0 helper, which refuses the new methods
  as `unknown_method`, and a 0.5.0 caller was answered by a 0.6.0 helper.

Not covered by this release's evidence:

- No update has yet arrived from the real release address; the first one will
  be the release after this. Every trial used a stand-in address that offered
  the same build.
- Windows and Linux packages are not signed. An update is checked against the
  release's checksum list, which shows it is the file the release holds.
- Putting the version before back after a new one fails to start ran with
  stand-in programs in the tests only.
- The companion's files were the same before and after each trial, so reloading
  it after an update was not seen.
- On macOS the helper cannot read Edge's folders. A connected profile is named
  by its account there, not by the name it has in Edge, and Edge setup stays by
  hand on macOS and Linux.
- On Linux the helper lists a window only when the window names its process.
  Small X programs that do not were left out of `desktop.targets` on the
  workstation and counted among its omissions. This is not new.
- The panel was not looked at on a device's display by the release's checks.
- Native control and the existing Edge profile suite were not run on a device.
- The Intel Mac app was signed, notarized and inspected but not run on Intel
  hardware, and no Windows ARM64 machine ran the package outside CI.
- No real sign-in was observed for this release on Windows or macOS. The
  sign-in entries and their code are unchanged since 0.4.4.
- An installation that is only used as a caller, with no helper running, does
  not look for releases.
- The Amplifier host checks and the image-only model task recorded for 0.3.0 were
  not repeated, and no reuse is claimed for them.

After publication, all 13 assets were downloaded anonymously and matched the
staged hashes and checksum manifest, so the published packages are
byte-identical to the ones exercised above. The address that the update check
reads served the release's checksum list, and the helpers on the Mac, both
Windows machines and the workstation each read it and reported 0.6.0 as the
newest release.

## Release 0.5.0

[Amplifier Reach 0.5.0](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.5.0)
was published from `216020cc1f1a5ce404832a1883c9af9db21583ba`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.5.0/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.5.0/SHA256SUMS.txt)
record the final artifacts and what was run on them. It changes what a person
and an assistant meet first. The companion's code is that of 0.4.4; its version
and build stamp are new.

What is new:

- The dashboard opens on a first screen. It names the assistant at work, where
  and for how long, shows Interrupt only while there is something to interrupt,
  and lists every connection with its access, when it was last used and a
  Disconnect button.
- `amplifier-reach connect --name NAME` gives an assistant on the same computer
  a link of its own, starts the helper when it is not running and prints a guide
  written for that installation. **Connect an assistant** on the first screen
  gives a person the message that asks an assistant to run it.
- For a full-computer caller, `control.status` names the link behind each
  running operation, background jobs carry `started_by`, and `links.list` says
  when each link was last used.
- On Windows, `browser.extension.load` and **Set up** beside a profile on the
  first screen put the companion into one Edge profile for the person.
  `browser.profiles` matches a profile set up this way to its companion.
- `call --params -` reads the parameters from standard input.
- The products are called Amplifier and Amplifier Reach throughout the text.
  Commands, identifiers and folder names are unchanged.

What was run before publication:

- All six native CI builds passed at the first attempt on the
  [final source](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/48712220734):
  Linux, Windows and macOS on x64 and ARM64. Both Mac architectures were signed
  and notarized. The apps extracted from the ZIPs and both DMGs passed signature,
  Gatekeeper and notarization-ticket checks.
- Browser tests drive the first screen that a helper serves, on all six CI
  platforms. Interrupt and the activity line appear only while something runs.
  **Connect an assistant** shows its message, copies it and selects it. Each
  connection shows when it was last used. **Set up** beside an Edge profile
  reports the profile connected or shows the steps by hand; in these tests the
  operation's answer comes from the test.
- In the release's CI run the packaged Windows program set up Edge for real, on
  x64 and on ARM64: the build machine's own Edge, a profile that had never been
  set up, Developer mode off, English, a screen 1024 pixels wide. The profile
  connected, the window the helper had opened was closed, and the profile list
  then matched that profile to its companion, in 13.1 and 33.9 seconds. In a
  window that narrow Edge folds the Developer mode switch into a menu; the
  helper shows the page smaller until the switch appears and puts it back to
  normal size afterwards.
- Tests run the same operation through the real engine against an imitation of
  Edge's window: Developer mode on and off, control names in another language,
  the narrow window, a person's input in between, Interrupt, a locked screen,
  and the answers when a control is not found or the profile does not connect.
- A check of what the release adds for an assistant on the same computer ran on
  each machine named below, against the helper there (18 each). `connect` gives
  the assistant a link of its own with a private link file. The command and the
  MCP entry it prints reach the helper through that link. A second `connect`
  reuses the link. Running work names the link that started it. `connect
  --prompt` and the first screen give the same message. `call --params -` reads
  standard input. A browser-only link is refused the hand-over message and Edge
  setup. After Disconnect the printed command is refused.
- The signed Apple silicon app replaced the published 0.4.4 on a Mac by the
  steps in [Update Amplifier Reach](UPDATING.md). State, pairing, links, the
  macOS grants and the sign-in entry carried over. Through the existing paired
  caller, run one after another, it passed information, file and process checks
  (21), background jobs, the boot identity, `wait` and `diagnose` (21), MCP over
  stdio, HTTP and the helper's own endpoint (20), a separate browser (32) and
  CDP attach, scoped links, handoff, activity yield and interruption (18). The
  listener check described under 0.4.2 passed (10), the cleanup check described
  under 0.4.1 passed with the installed app's own runner (9), and the connect
  check passed on the Mac (18). The companion, staged by `setup extension` and
  reloaded, reported the release's build in its handshake.
- The staged Windows x64 package replaced the published 0.4.4 on a Windows 11
  x64 machine. It was swapped into the folder the helper already ran from, so
  the program path, its firewall rules and its sign-in entry stayed the same,
  and identity and links carried over. Through the existing paired caller, run
  one after another, the same five suites passed (21, 21, 20, 32, 18), the
  listener check passed (10), and the connect check passed on the machine (18).
  No browser profile was connected to that helper, so the companion was staged
  and not reloaded.
- The Linux ARM64 package and the wheel each ran with the helper started in a C
  locale: information, file and process checks (20), background jobs, the boot
  identity, `wait` and `diagnose` (21), the connect check (18), a separate
  browser (32), a private desktop including typing outside the keymap (30) and
  MCP over stdio. The package also passed the cleanup check (9), the listener
  check (10), and recovered a running job after its helper was killed, without
  running it twice (8). The wheel ran with the locked dependencies, and the
  wheel rebuilt from the source package is identical. This does not establish
  wheel execution on every OS or unconstrained dependency resolution.
- The Linux ARM64 package was installed in a new disposable virtual machine
  (Ubuntu 24.04, Xfce, automatic sign-in), and start at sign-in was enabled
  there. After a real restart, `wait --since` with the old boot identity
  reported the machine ready with the boot changed. The desktop session had
  started the helper with the same device identity and link, and a job that was
  running at the restart reported `interrupted`. The listener check passed from
  an outside caller against that helper (10). Automatic sign-in stands in for a
  person signing in.
- The Windows ZIPs hold exactly the files of the final CI packages, and the
  companion files inside them are byte for byte those of the companion ZIP.
- A 0.5.0 caller was answered by a 0.4.4 helper, which refuses the new methods
  as `unknown_method`, and a 0.4.4 caller was answered by a 0.5.0 helper.

Not covered by this release's evidence:

- Edge setup did not run on a person's own Windows machine. With a display
  language other than English the helper takes the first button that switching
  Developer mode adds as Load unpacked; that route ran against the imitation
  only. The wide layout of Edge's Extensions page was gone through by hand
  before the operation was written, not by the operation. A profile whose
  companion was loaded earlier from another folder was not tried. The helper
  reads twelve levels of a window's controls; a layout that puts Edge's
  developer buttons deeper ends as `not_finished` with the steps by hand.
- Edge setup exists on Windows only. On macOS the helper also cannot read Edge's
  profile list, so the first screen offers one general button there.
- The first screen was not looked at on a device's display.
- Native control and the existing Edge profile suite were not run on a device.
  How the native backends observe and act is unchanged since 0.3.1; the Windows
  one gained the recognition of Edge's setup controls.
- One Windows machine ran the package before publication, and none on ARM64
  outside CI. What a second Windows machine showed after publication is
  recorded below.
- The Intel Mac app was signed, notarized and inspected but not run on Intel
  hardware.
- Linux x86_64 was exercised by CI only. What one Linux x86_64 machine showed
  after publication is recorded below.
- No real sign-in was observed for this release on Windows or macOS. The
  sign-in entries and their code are unchanged since 0.4.4.
- Nothing tells a person that a newer release exists. Updating is done by hand,
  following [Update Amplifier Reach](UPDATING.md).
- The Amplifier host checks and the image-only model task recorded for 0.3.0 were
  not repeated, and no reuse is claimed for them.

After publication, all 13 assets were downloaded anonymously and matched the
staged hashes and checksum manifest, so the Linux ARM64, Apple silicon and
Windows x64 downloads are byte-identical to the packages exercised above. The
downloaded Linux ARM64 package was the caller for the checks that follow.

After publication, the published Linux x86_64 package was installed on a Linux
x86_64 machine outside CI for the first time: a workstation running Ubuntu 26.04
desktop, reached over SSH, with no one signed in at its screen. By the steps in
[Agent setup](AGENT_SETUP.md) it downloaded the package from the release,
checked it against the checksum manifest and unpacked it in the user's home
folder. `installation autostart --enable --remote` wrote a systemd user unit,
and the helper was started through that unit. The machine's user did have a
desktop session; the packaged 0.5.0 helper could not ask the system about
sessions there, which 0.6.0 corrects. A link
made with `installation link` let an outside caller reach the helper's TLS
listener. Through that caller, run one after another:

- Information, file and process checks (20), background jobs, the boot identity,
  `wait` and `diagnose` (21), a separate browser (32), MCP over stdio, HTTP and
  the helper's own endpoint (20), and CDP attach, scoped links, handoff,
  activity yield and interruption (18) passed. The separate browser was the
  installed Microsoft Edge, run without a window.
- The listener check passed (10).
- On the machine itself the connect check (18) and the cleanup check (9) passed.

That machine's only desktop session type is Wayland. The helper there reports
native input and capture as unavailable and names a private desktop or the
browser route instead. The optional packages for a private desktop were not
installed at that time, so no native control ran on it. They were installed
later the same day. With 0.5.0 a browser window for a private desktop then did
not open on that machine, and some programs started through the helper failed
to load; 0.6.0 corrects both, as recorded above. A restart, a desktop sign-in
and the Edge companion were not exercised on that machine.

After publication, the published Windows x64 package also replaced 0.4.4 on a
second Windows 11 x64 machine. That machine downloaded the package from the
release and checked it against the checksum manifest. The package was swapped
into the folder the helper already ran from, so the program path, its firewall
rules and its sign-in entry stayed the same. Identity and links carried over,
and the installed build reports the sign-in entry as current. Through the
existing paired caller, run one after another, the five suites passed (21, 21,
20, 32, 18), the listener check passed (10), and the connect check passed on
the machine (18). After `setup extension`, the companion in the Edge profile
connected to that helper was reloaded through Amplifier Reach and reported the
release's build stamp in its handshake. Native control, the existing Edge
profile suite, Edge setup and the cleanup check were not run on that machine.

## Release 0.4.4

[Amplifier Reach 0.4.4](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.4.4)
was published from `fd777b1091b7f42e588f4763a59d14797693aab1`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.4.4/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.4.4/SHA256SUMS.txt)
record the final artifacts and what was run on them. It changes how the Mac
application appears in the menu bar and nothing else. The helper, the caller,
the interfaces and the companion's code are those of 0.4.3.

The change: the menu bar item showed the name "Amplifier Reach" as text, with a
dot in front while an agent had work on the Mac. It now shows the project's
mark, an R cut out of a filled square, as an image that takes the menu bar's
own colour. While an agent has work on the Mac, a dot sits on the square's top
right corner. The item keeps its width when the state changes. The name stays
in the item's tooltip, in the label a screen reader is given and in the menu.

- All six native CI builds passed on the
  [final source](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/48323486328):
  Linux, Windows and macOS on x64 and ARM64. Both Mac architectures were signed
  and notarized. The apps extracted from the ZIPs and both DMGs passed signature,
  Gatekeeper and notarization-ticket checks.
- A source test of the launcher ran on all six CI platforms. A drawing test ran
  on both Mac CI jobs (macOS 15) and, against the release source, on an Apple
  silicon Mac running macOS 27. It draws both states with the launcher's own
  function and checks that the image takes the bar's colour, is 18 points
  square, stays clear of its edges and is a filled square with the letter cut
  out of it, and that at work a dot sits on the top right corner with a gap
  around it while nothing else in the image changes.
- On that Mac the installed signed app was read in the real menu bar, through
  the helper in the signed-in session. Under 0.4.3 the item had the title
  "Amplifier Reach" and was 118 points wide, 133 while an agent worked. With
  this release it has no title and is 24 points wide in both states, and its
  tooltip and accessibility description name the product and the state. A
  capture of the item's own rectangle shows the square with the R when idle and
  the same with the dot while an agent's call runs. The two captures differ in
  the top right corner only.
- The signed Apple silicon app replaced the installed app on that Mac by the
  steps in [Update Amplifier Reach](UPDATING.md). It went in over 0.4.3 by way
  of a first signed build of this release, which drew the item differently and
  was never published. State, pairing, the macOS grants and the sign-in entry
  carried over. Through the existing paired caller, run one after another, it
  passed information, file and process checks (21), background jobs, the boot
  identity, `wait` and `diagnose` (21), MCP over stdio, HTTP and the helper's
  own endpoint (20), a separate browser (32) and CDP attach, scoped links,
  handoff, activity yield and interruption (18). The listener check described
  under 0.4.2 passed (10), and the cleanup check described under 0.4.1 passed
  with the installed app's own runner (9). The companion, staged by
  `setup extension` and reloaded, reported the release's build in its handshake.
- The Linux ARM64 package and the wheel each ran with the helper started in a C
  locale: information, file and process checks (20), background jobs, the boot
  identity, `wait` and `diagnose` (21), a separate browser (32), a private
  desktop including typing outside the keymap (30) and MCP over stdio. The
  package also passed the cleanup check (9), the listener check (10), and
  recovered a running job after its helper was killed, without running it twice
  (8). The wheel ran with the locked dependencies, and the wheel rebuilt from
  the source package is identical. This does not establish wheel execution on
  every OS or unconstrained dependency resolution.
- The Linux ARM64 package was installed in a new disposable virtual machine
  (Ubuntu 24.04, Xfce, automatic sign-in), and start at sign-in was enabled
  there. After a real restart, `wait --since` with the old boot identity
  reported the machine ready with the boot changed. The desktop session had
  started the helper with the same device identity and link, and a job that was
  running at the restart reported `interrupted`. The listener check passed from
  an outside caller against that helper (10). Automatic sign-in stands in for a
  person signing in.
- The Windows ZIPs hold exactly the files of the final CI packages, and the
  companion files inside them are byte for byte those of the companion ZIP.

Not covered by this release's evidence:

- The menu bar was read in one appearance, on one Mac running macOS 27 with two
  pixels to the point. The other appearance was drawn off screen only. macOS 13
  and 14, which the application still supports, were not tried, and neither was
  a display with one pixel to the point, where the gap around the dot is one
  pixel wide.
- Opening the item's menu was not exercised for this release. The menu's code
  is unchanged.
- How the item reads at a glance is a matter of taste that no check here
  measures.
- The update from 0.4.3 straight to the released Mac build was not made.
- No Windows machine ran the 0.4.4 packages outside CI before publication. The
  sources that go into them differ from 0.4.3 in the version only. What two
  Windows machines showed after publication is recorded below.
- On the Mac, native control and the existing Edge profile suite were not
  repeated for this release. The native backends and the companion's code are
  unchanged since 0.4.2.
- Start at sign-in was observed with a real session start on Linux only. On
  Windows and macOS the entry is written on real machines and the installed
  build reports it as current, but no real sign-in has been observed. What one
  Windows machine showed after publication is recorded below.
- A job across a device restart was exercised on Linux only.
- The Intel Mac app was signed, notarized and inspected but not run on Intel
  hardware. Linux x86_64 was exercised by CI only.
- The Amplifier host checks and the image-only model task recorded for 0.3.0 were
  not repeated, and no reuse is claimed for them.

After publication, all 13 assets were downloaded anonymously and matched the
staged hashes and checksum manifest. The Linux ARM64 and Apple silicon downloads
are byte-identical to the packages exercised above. The downloaded Linux ARM64
package was the caller for the Windows checks that follow.

After publication, the published Windows x64 package replaced the installed
0.4.3 build on two Windows 11 x64 machines. Each downloaded the package from the
release and checked it against the checksum manifest, and it was swapped into the
folder the helper already ran from, so the program path and its firewall rules
stayed the same. One of the machines had been restarted since its last update
and has no sign-in entry, so no helper was running there; the new build was
swapped in and then started. State, pairing and links carried over, and on the
machine that has a sign-in entry the installed build reports it as current. On
both machines, through the existing paired caller:

- Run one after another, information, file and process checks (21), background
  jobs, the boot identity, `wait` and `diagnose` (21), a separate browser (32)
  and CDP attach, scoped links, handoff, activity yield and interruption (18)
  passed.
- MCP over stdio, HTTP and the helper's own endpoint passed on one machine (20).
  On the other, 19 of the 20 checks passed in the first run: one `system.info`
  call through the HTTP adapter did not return the device, and the check did not
  record why. Two further runs of the suite passed (20 each), and the same call
  repeated 25 times returned the device every time. That machine is reached
  over the route recorded under 0.4.2, which leaves some connection attempts
  unanswered. Whether that was the cause here is not established.
- The listener check passed (10 each).
- After `setup extension`, the helper reported the build stamp of the released
  companion ZIP. On one machine the companion, reloaded through Amplifier Reach, reported
  the same stamp in its handshake. On the other no browser profile was
  connected to the helper, so the companion was not reloaded there.

Native control, the existing Edge profile suite and the cleanup check were not
run on Windows.

Start at sign-in was then enabled on the Windows machine that had none, and a
real session start was observed there a day after publication. The machine
restarted, and Windows signed its user in again by itself, into a locked
session. The shell's own log shows it starting that user's sign-in entries one
after another, 30 seconds apart. It reached the Amplifier Reach entry 3 minutes 38
seconds after the sign-on, and 5 seconds later the helper was running in the
user's session with the remote listener, the same identity and the same links.
No firewall or other prompt was waiting, and the firewall rules for the program
were the same three as before. Through the existing paired caller, information,
file and process checks passed (21). What this does not show: a sign-in at
which a person enters a password, whether the 30 seconds between entries is
particular to a locked session, and anything about macOS, where no real sign-in
has been observed.

## Release 0.4.3

[Amplifier Reach 0.4.3](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.4.3)
was published from `372786b78b5c038d48a89e4e645fa58766d742f7`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.4.3/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.4.3/SHA256SUMS.txt)
record the final artifacts and what was run on them. It fixes a weakness in the
helper's state store, changes how a caller opens its connection, and adds no
interfaces.

The weakness: the helper's state store opened a database connection for every
read or write and left closing it to the garbage collector, so connections
stayed open after their work and piled up under many requests. Requests without
a valid credential added to the pile, so a machine that could reach the remote
port could contribute without being paired. A process may hold only so many open
files (256 by default for an application on macOS). Close to that limit a helper
cannot reliably accept a connection or open a file, so requests can fail, an
Interrupt included. No pairing, credential or access check was bypassed. Every
release before 0.4.3 has this. Each connection is now closed when its unit of
work ends.

The caller change: a caller opened each connection to a helper once. An attempt
that got no answer failed the call after ten seconds, or, on the connection that
carries the request, waited for the operating system's own retries. A caller now
opens a connection in up to four attempts within the same ten seconds (three
from Windows). An attempt that gets no answer is given up and the next uses a
new connection. Nothing has been sent at that point, so no request is repeated.
A refused connection is still reported without another attempt.

- All six native CI builds passed on the
  [final source](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/48140689939):
  Linux, Windows and macOS on x64 and ARM64. Both Mac architectures were signed
  and notarized. The apps extracted from the ZIPs and both DMGs passed signature,
  Gatekeeper and notarization-ticket checks.
- The weakness was found on a Mac while this release was being qualified. With
  four check suites in parallel against a signed build of the source before the
  store change, 11 of 105 rounds had a call fail in connection setup, with the
  connection reset or left unanswered. The helper there held 28 open files at
  rest and up to 212 during a round, 182 of them on its state database. With
  this release's signed app the same load left at most 21 open files, none on
  the database, and no connection failed in 20 rounds.
- Helpers started from the published 0.4.2 Linux ARM64 package and from this
  release's ran under the same two loads. Under four suites in parallel the
  0.4.2 helper held up to 69 open files, 54 of them on its state database, and
  this release's up to 23, with 2 on the database. Under requests with an
  unknown credential from 16 threads the figures were 165 and 145 against 29
  and 6.
- The same two helpers were then allowed 256 open files each and given requests
  with an unknown credential from 96 threads while a paired caller kept calling
  and sent an Interrupt every two seconds. The 0.4.2 helper reached 188 open
  files, 169 on the database; this release's reached 27, with 6 on the database.
  No paired call or Interrupt failed in either run.
- The caller change was checked on the route recorded under 0.4.2, which leaves
  one or two connection attempts in a hundred unanswered. For four minutes,
  three kinds of calls were each made twice a second. This release's wheel made
  1,270 calls and its Linux package's command 2,751. None failed, and the
  slowest took 6.7 seconds. With the published 0.4.2 caller, 4 of 1,115 calls
  failed after ten seconds and others took up to 36 seconds.
- The signed Apple silicon app replaced the installed app on a Mac by the steps
  in [Update Amplifier Reach](UPDATING.md). It went in over 0.4.2 by way of a
  first signed build of this release, which was superseded by the store change
  and never published. State, pairing, the macOS grants and the sign-in entry
  carried over. Through the existing paired caller, run one after another, it
  passed information, file and process checks (21), background jobs, the boot
  identity, `wait` and `diagnose` (21), MCP over stdio, HTTP and the helper's
  own endpoint (20), a separate browser (32) and CDP attach, scoped links,
  handoff, activity yield and interruption (18). The listener check described
  under 0.4.2 passed (10), and the cleanup check described under 0.4.1 passed
  with the installed app's own runner (9). After `setup extension` and a reload,
  the companion's handshake reported the release's build.
- The Linux ARM64 package and the wheel each ran with the helper started in a C
  locale: information, file and process checks (20), background jobs, the boot
  identity, `wait` and `diagnose` (21), a separate browser (32), a private
  desktop including typing outside the keymap (30) and MCP over stdio. The
  package also passed the cleanup check (9), the listener check (10), and
  recovered a running job after its helper was killed, without running it twice
  (8). The wheel ran with the locked dependencies, and the wheel rebuilt from
  the source package is identical. This does not establish wheel execution on
  every OS or unconstrained dependency resolution.
- The Linux ARM64 package was installed in a new disposable virtual machine
  (Ubuntu 24.04, Xfce, automatic sign-in), and start at sign-in was enabled
  there. After a real restart, `wait --since` with the old boot identity
  reported the machine ready with the boot changed. The desktop session had
  started the helper with the same device identity and link, and a job that was
  running at the restart reported `interrupted`. The listener check passed from
  an outside caller against that helper (10). Automatic sign-in stands in for a
  person signing in.
- The Windows ZIPs hold exactly the files of the final CI packages, and the
  companion files inside them are byte for byte those of the companion ZIP.

Not covered by this release's evidence:

- Whether requests without a valid credential alone can bring a helper to its
  limit was not established. Against a 0.4.2 Linux helper allowed 256 open files
  they left up to 169 connections open, and no paired call or Interrupt failed.
  That load was run against Linux helpers only.
- On the Mac the count came within reach of the limit under four suites from a
  paired caller, and single calls failed there. That the limit itself was
  reached was not observed. Counts were sampled several times a second, so a
  higher count between two samples is possible.
- With four suites in parallel against the Mac, 2 of the 20 rounds still had a
  failed check that was not a failed connection. The suites cancel each other's
  work through device-wide Interrupts, which is why the suite results above are
  from runs one after another. The Mac was busy with other work throughout,
  with load averages between 23 and 60 on 16 cores.
- Only the attempt to open the TCP connection is repeated. A connection that is
  answered and then stalls during TLS or while a request is in flight still
  waits for the call's timeout. A route that needs more than five seconds to
  answer a connection attempt, or four from a Windows caller, no longer works;
  before, the limit was ten seconds.
- The live check of the caller change ran on one route from one Linux caller.
  From Windows and macOS callers its three unit tests ran in CI. What leaves
  connection attempts unanswered on that route is not established; it is
  outside the helper.
- No Windows machine ran the 0.4.3 packages outside CI before publication. The
  store change's two unit tests ran on all six CI platforms. What two Windows
  machines showed after publication is recorded below.
- On the Mac, native control and the existing Edge profile suite were not
  repeated for this release. The native backends and the companion's code are
  unchanged since 0.4.2.
- Start at sign-in was observed with a real session start on Linux only. On
  Windows and macOS the entry is written on real machines and the installed
  build reports it as current, but no real sign-in has been observed.
- A job across a device restart was exercised on Linux only.
- The Intel Mac app was signed, notarized and inspected but not run on Intel
  hardware. Linux x86_64 was exercised by CI only.
- The Amplifier host checks and the image-only model task recorded for 0.3.0 were
  not repeated, and no reuse is claimed for them.

After publication, all 13 assets were downloaded anonymously and matched the
staged hashes and checksum manifest. The Linux ARM64 and Apple silicon downloads
are byte-identical to the packages exercised above. The downloaded Linux ARM64
package was the caller for the Windows checks that follow.

After publication, the published Windows x64 package replaced the installed
0.4.2 build on two Windows 11 x64 machines. Each downloaded the package from the
release and checked it against the checksum manifest, and it was swapped into the
folder the helper already ran from, so the program path and its firewall rules
stayed the same. One of the machines had been restarted since its last update
and has no sign-in entry, so no helper was running there; the new build was
swapped in and then started. State, pairing and links carried over, and on the
machine that has a sign-in entry the installed build reports it as current. On
both machines, through the existing paired caller:

- Run one after another, information, file and process checks (21), background
  jobs, the boot identity, `wait` and `diagnose` (21), a separate browser (32),
  MCP over stdio, HTTP and the helper's own endpoint (20), and CDP attach,
  scoped links, handoff, activity yield and interruption (18) passed.
- The listener check passed (10 each).
- After `setup extension`, the helper reported the build stamp of the released
  companion ZIP. On one machine the companion, reloaded through Amplifier Reach, reported
  the same stamp in its handshake. On the other no browser profile was
  connected after the restart, so the companion was not reloaded there.
- The helper's open handles were read once a second across the suites and the
  listener check. They stayed between 308 and 341 on one machine and between
  309 and 358 on the other. No such count was taken on 0.4.2 there, so this is
  not a before-and-after comparison.

Native control, the existing Edge profile suite and the cleanup check were not
run on Windows.

## Release 0.4.2

[Amplifier Reach 0.4.2](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.4.2)
was published from `9710ec28dd98e4a57129be528ec5bbd2cb51cba2`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.4.2/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.4.2/SHA256SUMS.txt)
record the final artifacts and what was run on them. It fixes a weakness in the
remote listener and two Windows defects, and adds no interfaces.

The weakness: the helper completed each remote connection's TLS handshake inside
the loop that accepts connections. One connection to the remote port that never
started TLS therefore held back every new request to that port until it closed,
an Interrupt from a remote caller included. Any machine that could reach the
port could do this without being paired. Work already running continued
meanwhile. No pairing, credential or access check was bypassed, and the local
dashboard and a caller on the device itself were not affected. Every release
before 0.4.2 has this listener code. Each remote connection now completes TLS in
its own thread, and has ten seconds per read to do so and to send its request
line and headers; otherwise the helper closes it.

Below, "the listener check" opens connections to a helper's remote port that
never start TLS. While they are open it times a TLS handshake and a request,
starts a 30-second process and interrupts it, and reads how long the helper
keeps the silent connections.

- All six native CI builds passed on the
  [final source](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/47539137832):
  Linux, Windows and macOS on x64 and ARM64. Both Mac architectures were signed
  and notarized. The apps extracted from the ZIPs and both DMGs passed signature,
  Gatekeeper and notarization-ticket checks.
- The listener check passed in three places before publication (10 each):
  against the final Linux ARM64 package, from an outside caller against a helper
  that a desktop session had started in a disposable virtual machine, and on a
  Mac running the signed Apple silicon app over its paired route. In each, a
  request was answered and the Interrupt accepted in under a second, the process
  ended within a second of the Interrupt, and the helper closed the silent
  connections after ten seconds. The same check fails against the published
  0.4.1 Linux ARM64 package: 4 of its 10 steps pass, and the handshake, the
  request and the Interrupt do not get through.
- The signed Apple silicon app replaced an installed 0.4.1 app on a Mac by the
  steps in [Update Amplifier Reach](UPDATING.md). State, pairing, the macOS
  grants and the sign-in entry carried over. Through the existing paired caller
  it passed information, file and process checks (21), background jobs, the boot
  identity, `wait` and `diagnose` (21), MCP over stdio, HTTP and the helper's
  own endpoint (20), a separate browser (32) and CDP attach, scoped links,
  handoff, activity yield and interruption (18). The cleanup check described
  under 0.4.1 passed with the installed app's own runner (9). After
  `setup extension` and a reload, the companion's handshake reported the
  release's build.
- The Linux ARM64 package and the wheel each ran with the helper started in a C
  locale: information, file and process checks (20), background jobs, the boot
  identity, `wait` and `diagnose` (21), a separate browser (32), a private
  desktop including typing outside the keymap (30) and MCP over stdio. The
  package also passed the cleanup check (9) and recovered a running job after
  its helper was killed, without running it twice (8). The wheel ran with the
  locked dependencies, and the wheel rebuilt from the source package is
  identical. This does not establish wheel execution on every OS or
  unconstrained dependency resolution.
- The Linux ARM64 package was installed in a new disposable virtual machine
  (Ubuntu 24.04, Xfce, automatic sign-in), and start at sign-in was enabled
  there. After a real restart, `wait --since` with the old boot identity
  reported the machine ready with the boot changed. The desktop session had
  started the helper with the same device identity and link, and a job that was
  running at the restart reported `interrupted`. Automatic sign-in stands in for
  a person signing in.
- The Windows ZIPs hold exactly the files of the final CI packages, and the
  companion files inside them are byte for byte those of the companion ZIP.

Not covered by this release's evidence:

- No Windows machine ran the 0.4.2 packages outside CI before publication. On
  Windows and on an Intel Mac the listener change was covered by its two unit
  tests in CI, and the two Windows fixes by their tests in CI. What two Windows
  machines showed after publication is recorded below.
- The time limit applies to each read, not to the handshake or the request head
  as a whole, and the number of simultaneous connections is not limited.
- On the Mac, native control and the existing Edge profile suite were not
  repeated for this release. The native backends and the companion's code are
  unchanged since 0.4.1.
- Start at sign-in was observed with a real session start on Linux only. On
  Windows and macOS the entry is written on real machines and the installed
  build reports it as current, but no real sign-in has been observed.
- A job across a device restart was exercised on Linux only.
- The Intel Mac app was signed, notarized and inspected but not run on Intel
  hardware. Linux x86_64 was exercised by CI only.
- The Amplifier host checks and the image-only model task recorded for 0.3.0 were
  not repeated, and no reuse is claimed for them.

After publication, all 13 assets were downloaded anonymously and matched the
staged hashes and checksum manifest. The Linux ARM64 and Apple silicon downloads
are byte-identical to the packages exercised above; no downloaded binary was run
again on those two platforms.

After publication, the published Windows x64 package replaced the installed
0.4.1 build on two Windows 11 x64 machines. Each downloaded the package from the
release and checked it against the checksum manifest, and it was swapped into the
folder the helper already ran from, so the program path and its firewall rules
stayed the same. State, pairing and links carried over, and on the machine that
has a sign-in entry the installed build reports it as current. On both machines:

- The listener check passed over the existing paired route (10 each). A request
  and the Interrupt got through in under a second while connections that never
  started TLS were open, and the helper closed those after ten seconds.
- With four suites running in parallel, information, file and process checks
  (21), MCP over stdio, HTTP and the helper's own endpoint (20), a separate
  browser (32) and CDP attach, scoped links, handoff, activity yield and
  interruption (18) passed, on one machine in three rounds. Background jobs,
  the boot identity, `wait` and `diagnose` (21) passed afterwards.
- After `setup extension`, the helper reported the build stamp of the released
  companion ZIP, and the companion, reloaded through Amplifier Reach, reported the same
  stamp in its handshake. On 0.4.1 the two had differed on both machines.
- The activity update files that earlier helpers had left in the state folder
  (22 and 10) were still there after the new helper started and were gone after
  its first activity. The helper removes them when it first reports activity,
  not at its start as the release notes first said; the notes were corrected.
  None were left after the suites.

Native control, the existing Edge profile suite and the cleanup check were not
run on Windows.

The stalls recorded under 0.4.1 were seen again on the same machine with 0.4.2.
With requests arriving from the remote caller several times a second, single
connections from that caller still failed after ten seconds or took about 68
seconds, on 0.4.2 as on 0.4.1. At the same moments, requests made on the machine
itself straight to the helper's remote listener were all answered within a tenth
of a second (575 of 575), as were requests made there to the address that remote
callers use (574 of 574). In another run, pings from the caller were not lost
while its connections stalled. On that machine remote connections reach the
helper through a TCP forward in front of it. The stalls therefore arise on that
route, not in the helper, and the listener change neither caused nor cured
them. Their cause is not established. The listener weakness is a separate
finding from the same investigation: the listener check fails against the 0.4.1
Linux package and passes against 0.4.2 on Linux, macOS and these two Windows
machines.

## Release 0.4.1

[Amplifier Reach 0.4.1](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.4.1)
was published from `01cde972ce40842af593c7232c87cb4e969e3f2b`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.4.1/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.4.1/SHA256SUMS.txt)
record the final artifacts and what was run on them. It fixes how separate
browsers are cleaned up and adds no interfaces. Below, "the cleanup check" owns
a helper, opens and closes separate browsers through the CLI and counts their
processes and profile folders. It then terminates the helper with a browser
open and reads what the next helper's first browser start removes.

- All six native CI builds passed on the
  [final source](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/47391251884):
  Linux, Windows and macOS on x64 and ARM64. Both Mac architectures were signed
  and notarized. The apps extracted from the ZIPs and both DMGs passed signature,
  Gatekeeper and notarization-ticket checks.
- The signed Apple silicon app replaced an installed 0.4.0 app on a Mac by the
  steps in [Update Amplifier Reach](UPDATING.md). State, pairing, the macOS
  grants and the sign-in entry carried over. Through the existing paired caller
  it passed information, file and process checks (21), background jobs, the boot
  identity, `wait` and `diagnose` (21), MCP over stdio, HTTP and the helper's
  own endpoint (20), a separate browser (32), CDP attach, scoped links, handoff,
  activity yield and interruption (18), an existing Edge profile through the
  companion (85) and native control of an owned Edge window, including clipboard
  write and read (25). After `setup extension` and a reload, the companion's
  handshake reported the release's build.
- On that Mac the cleanup check passed with the installed app's own runner as a
  second, local-only helper on a scratch state folder (9). After the suites that
  open no window, the installed helper had left no browser process and no
  profile folder. A visible browser that still had a page after the native
  check ended when that page was closed, and its profile folder was removed.
- The Linux ARM64 package and the wheel each ran with the helper started in a C
  locale: information, file and process checks (20), background jobs, the boot
  identity, `wait` and `diagnose` (21), a separate browser (32), a private
  desktop including typing outside the keymap (30) and MCP over stdio. The
  package also passed the cleanup check (9) and recovered a running job after
  its helper was killed, without running it twice (8). The wheel ran with the
  locked dependencies, and the wheel rebuilt from the source package is
  identical. This does not establish wheel execution on every OS or
  unconstrained dependency resolution.
- The Linux ARM64 package was installed in a new disposable virtual machine
  (Ubuntu 24.04, Xfce, automatic sign-in), and start at sign-in was enabled
  there. After a real restart, `wait --since` with the old boot identity
  reported the machine ready with the boot changed. The desktop session had
  started the helper with the same device identity and link, and a job that was
  running at the restart reported `interrupted`. Automatic sign-in stands in for
  a person signing in.
- The Windows ZIPs hold exactly the files of the final CI packages.

Not covered by this release's evidence:

- No Windows machine ran the 0.4.1 packages outside CI before publication. CI
  installs the package on Windows x64 and Windows 11 ARM and runs the package
  check and the native check there. The native backends are unchanged since
  0.3.1 apart from version metadata.
- The cleanup check runs on Linux and macOS only. On Windows the fixes are
  covered by the browser tests in CI.
- Profile folders that 0.4.0 and earlier left behind are not removed; they
  carry no owner lock, so nothing can tell that they are unused.
- Start at sign-in was observed with a real session start on Linux only. On
  Windows and macOS the entry is written on real machines, and on the Mac the
  installed build reports it as current after the update, but no real sign-in
  has been observed.
- A job across a device restart was exercised on Linux only. A power cut was
  exercised on `main` before 0.4.0, not on a release package.
- The 0.4.1 companion was loaded in one Edge profile on one Mac before
  publication. Its code is the 0.4.0 companion's; only its version differs.
- The Intel Mac app was signed, notarized and inspected but not run on Intel
  hardware. Linux x86_64 was exercised by CI only.
- The Amplifier host checks and the image-only model task recorded for 0.3.0 were
  not repeated, and no reuse is claimed for them.

After publication, all 13 assets were downloaded anonymously and matched the
staged hashes and checksum manifest. The Linux ARM64 and Apple silicon downloads
are byte-identical to the packages exercised above; no downloaded binary was run
again on those two platforms.

After publication, the Windows x64 package replaced the installed build on two
Windows 11 x64 machines, one running 0.3.1 and one a 0.3.0 build. It was swapped
into the folder the helper already ran from, so the program path and its
firewall rules stayed the same. State, pairing and links carried over, and on
the machine that has a sign-in entry the installed build reports it as current.
Through their existing paired callers both machines passed information, file
and process checks (21), background jobs, the boot identity, `wait` and
`diagnose` (21), MCP over stdio, HTTP and the helper's own endpoint (20), a
separate browser (32) and CDP attach, scoped links, handoff, activity yield and
interruption (18). After `setup extension`, each machine's companion was
reloaded through Amplifier Reach and its handshake reported 0.4.1. Native control, the
existing Edge profile suite and the cleanup check were not run on Windows.

Three things were seen on those machines:

- With four suites running in parallel against one machine, new requests to its
  helper stalled several times, for up to about a minute, and once an Interrupt
  arrived only after the process it should have cancelled had ended. The same
  suites passed there when run one at a time and in two later parallel runs,
  and in parallel on the other machine. When this was written the cause was
  taken to be in the helper. The investigation found the listener weakness
  described under 0.4.2, which was handled under the
  [security policy](../SECURITY.md) and can produce such stalls. It is not what
  produced these: they continued on that machine with 0.4.2 and arise on the
  route in front of its helper, as recorded under 0.4.2.
- In the first parallel run `process.remove` refused one job right after it was
  cancelled. The same check passed on the next run; the refusal's text was not
  recorded.
- The companion files inside the Windows packages have CRLF line endings. A
  Windows helper therefore reports a companion build stamp that differs from
  the stamp of the released companion ZIP, although the code is the same.

## Release 0.4.0

[Amplifier Reach 0.4.0](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.4.0)
was published from `76bfe2164ca5663dcd6cda782fda230504ad8306`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.4.0/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.4.0/SHA256SUMS.txt)
record the final artifacts and what was run on them. It adds background jobs,
the boot identity with `wait`, `diagnose` and the opt-in start at sign-in. Below,
"the additions" means the checks of those interfaces.

- All six native CI builds passed on the
  [final source](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/47284547807):
  Linux, Windows and macOS on x64 and ARM64. Both Mac architectures were signed
  and notarized. The apps extracted from the ZIPs and both DMGs passed signature,
  Gatekeeper and notarization-ticket checks.
- The signed Apple silicon app replaced an installed 0.3.1 app on a Mac by the
  steps in [Update Amplifier Reach](UPDATING.md). State, pairing, the macOS
  grants and the sign-in entry carried over. Through the existing paired caller
  it passed information, file and process checks (21), the additions (21), MCP
  over stdio, HTTP and the helper's own endpoint (20), a separate browser (32),
  CDP attach, scoped links, handoff, activity yield and interruption (18), an
  existing Edge profile through the companion (85) and native control of an
  owned Edge window, including clipboard write and read (25). After
  `setup extension` and a reload, the companion's handshake reported the
  release's build. Before the update, the app extracted from the same ZIP ran
  as a second, local-only helper on a scratch state folder and recovered a
  running job after that helper was killed (8).
- The Linux ARM64 package and the wheel each ran with the helper started in a C
  locale: information, file and process checks (20), the additions (21), a
  separate browser (32), a private desktop including typing outside the keymap
  (30) and MCP over stdio. The package also recovered a running job after its
  helper was killed, without running it twice (8). The wheel ran with the locked
  dependencies, and the wheel rebuilt from the source package is identical. This
  does not establish wheel execution on every OS or unconstrained dependency
  resolution.
- The Linux ARM64 package was installed in a new disposable virtual machine
  (Ubuntu 24.04, Xfce, automatic sign-in), and start at sign-in was enabled
  there. After a real restart, `wait --since` with the old boot identity
  reported the machine ready with the boot changed. The desktop session had
  started the helper with the same device identity and link, and a job that was
  running at the restart reported `interrupted`. Automatic sign-in stands in for
  a person signing in.
- The Windows ZIPs hold exactly the files of the final CI packages.

Not covered by this release's evidence:

- No Windows machine ran the 0.4.0 packages outside CI. CI installs the package
  on Windows x64 and Windows 11 ARM and runs the package check and the native
  check there. The native backends are unchanged since 0.3.1 apart from version
  metadata.
- Start at sign-in was observed with a real session start on Linux only. On
  Windows and macOS the entry is written on real machines, and on the Mac the
  installed build reports it as current after the update, but no real sign-in
  has been observed.
- A job across a device restart was exercised on Linux only. A power cut was
  exercised on `main` before the release, not on the release package.
- The 0.4.0 companion was loaded in one Edge profile on one Mac.
- The Intel Mac app was signed, notarized and inspected but not run on Intel
  hardware. Linux x86_64 was exercised by CI only.
- The Amplifier host checks and the image-only model task recorded for 0.3.0 were
  not repeated, and no reuse is claimed for them.

After publication, all 13 assets were downloaded anonymously and matched the
staged hashes and checksum manifest. The Linux ARM64 and Apple silicon downloads
are byte-identical to the packages exercised above; no downloaded binary was run
again.

## Release 0.3.1

[Amplifier Reach 0.3.1](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.3.1)
was published from `39e74b190e7dd501d6b3be80101f8d75d7efe421`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.3.1/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.3.1/SHA256SUMS.txt)
record the final artifacts and what was run on them. It is a fix release and adds
no interfaces.

- All six native CI builds passed on the
  [final source](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/47021610320):
  Linux, Windows and macOS on x64 and ARM64. Both Mac architectures were signed
  and notarized. The apps extracted from the ZIPs and both DMGs passed signature,
  Gatekeeper and notarization-ticket checks.
- The signed Apple silicon app replaced an installed 0.3.0 app on a Mac by the
  steps in [Update Amplifier Reach](UPDATING.md). State, pairing and the
  Accessibility grant carried over. Through the existing paired caller it passed
  information, file and process checks (21), MCP over stdio, HTTP and the
  helper's own endpoint (20), a separate browser (32), CDP attach, scoped links,
  handoff, activity yield and interruption (18), an existing Edge profile through
  the companion (86) and native control of an owned Edge window (23). The
  companion reconnected by itself after the helper restart; after
  `setup extension` and a reload its handshake reported the release's build.
  Clipboard read and write were not exercised on that Mac.
- The Linux ARM64 package and the wheel each ran with the helper started in a C
  locale: information, file and process checks (20), a separate browser (32), a
  private desktop including typing outside the keymap (30) and MCP over stdio.
  The wheel ran with the locked dependencies, and the wheel rebuilt from the
  source package is identical. This does not establish wheel execution on every
  OS or unconstrained dependency resolution.
- The Windows ZIPs hold exactly the files of the final CI packages.

Reused checks are limited to the source recorded in the receipt:

| Evidence | Original source | Scope and limits |
| --- | --- | --- |
| Windows 11 x64 with the installed CI package | `74487b2` | Information, files and processes (21), MCP (20), a separate browser (32), links and CDP (18), an existing Edge profile (85) and native control (26). Since that build only version metadata, Linux and macOS packaging files and tests changed. The release ZIP itself was not installed on a Windows machine. |

Not covered by this release's evidence: the Amplifier host checks and the image-only
model task recorded for 0.3.0 were not repeated, and no reuse is claimed for them
because native backends, browser code and the companion changed. The Intel Mac
app was signed, notarized and inspected but not run on Intel hardware. Windows on
ARM and Linux x86_64 were exercised by CI only.

After publication, all 13 assets were downloaded anonymously and matched the
staged hashes and checksum manifest. The Linux ARM64 and Apple silicon downloads
are byte-identical to the packages exercised above; no downloaded binary was run
again.

## Release 0.3.0

[Amplifier Reach 0.3.0](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.3.0)
was published from `08b6507835b3e56c5d1f237ce3e2b025f468ef61`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.3.0/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.3.0/SHA256SUMS.txt)
record the final artifacts, original test identities and scoped evidence reuse.

- All six native CI builds passed on the
  [final source](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/46347078380):
  Linux, Windows and macOS on x64 and ARM64. Both Mac architectures passed signed
  and notarized app/DMG checks, ZIP extraction and package identity checks.
- Fresh wheel and source-package checks covered rebuilding from the source
  archive, installed help and identity, quiet helper start/reuse, scoped setup,
  browser input/readback, and SDK MCP discovery and Unicode input. The wheel ran
  on Linux ARM64 with the locked dependencies; this does not establish wheel
  execution on every OS or unconstrained dependency resolution.
- Actual Amplifier AppService connections used SDK MCP and packaged helpers on
  macOS, Windows and Linux. The final Apple silicon package passed foreground
  discovery, scoped images, native Unicode typing and independently observed
  keyboard zoom to 200% and back to 100%. It also passed activity yield and
  independently reachable interruption, stale-work rejection and fresh work
  without Resume. These tests used synthetic conversations and owned windows;
  they did not invoke a paid model through Amplifier.
- Final Windows and Linux packages passed separate identity, MCP discovery,
  Unicode input/readback and image checks. Their native behavior evidence below
  retains its earlier source identity. The Windows and Mac activity checks used
  reported viewer events; the Linux check used its private X11 desktop. These
  are not new physical-human hardware trials.

Reused checks are limited to the unchanged source recorded in the receipt:

| Evidence | Original source | Scope and limits |
| --- | --- | --- |
| Windows and Linux native control through Amplifier | `79737a6` | Exact foreground, scoped images, native input, activity yield, interruption and fresh work. Final package and MCP readback checks are separate. |
| Real image-only model task and interruption | `448a4ad` | OpenAI `gpt-6.2-sol` through the installed caller's SDK MCP path; an admitted task was interrupted, then a fresh task completed with independent readback. Unchanged intelligence and control code is mapped explicitly; final method discovery and UTF-8 decoding were tested anew. This is not a model task through Amplifier. |
| Existing-profile Edge companion | `5f96681` | Actual native messaging, DOM/CDP use, retained state, reload and archives. Companion/browser/archive code is unchanged apart from the manifest version; new registration ownership checks and a new physical setup run are outside this reused evidence. |

The Mac test exercised the isolated public runner and signed native helper while
preserving the normal installation. It did not launch the outer app's quiet-start
route or establish physical Intel Mac acceptance. Amplifier's own product release
is separate from these observed host integration checks.

After publication, all 13 assets were downloaded anonymously and matched the
staged hashes and checksum manifest. The downloaded Linux ARM64 package passed
ten runtime checks covering CLI/HTTP MCP discovery, authenticated identity,
browser input/readback and screenshots, restart, and fresh work after interruption.
Its browser and OS prerequisites were already installed. This check did not
execute the other downloaded platform binaries or establish an external managed
host connection; the Amplifier checks above provide their own host evidence.

## Release 0.2.0

[Amplifier Reach 0.2.0](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.2.0)
was published from `9868df1a02f23fae396696d24cf46b5bfb251028`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.2.0/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.2.0/SHA256SUMS.txt)
bind the evidence to the exact downloads.

- All six native CI builds passed: Linux, Windows and macOS on x64 and ARM64.
  macOS DMGs and ZIPs are signed and notarized.
- Physical-device checks covered macOS Edge profiles and keyboard zoom,
  Pi-to-Windows control through a managed agent's authenticated HTTP MCP
  connection, and Linux browser/private-desktop control. The receipt identifies
  which checks ran on the final package and which reuse unchanged source.
- Fresh wheel and source-package installs passed. A real model-backed task entered
  and submitted a visual value, then independently confirmed the result.

After publication, all 13 assets were downloaded anonymously and matched the
prepared hashes. The downloaded Linux ARM64 binary passed nine runtime checks,
including browser input/readback, screenshots, authenticated HTTP MCP, identity
after restart, and fresh work after interruption without Resume. This public
download check does not claim execution of every downloaded platform binary.

## Choose a release

Use the [latest published release](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/latest)
for downloads and release notes. Each release carries its own **QUALIFICATION.json**
and **SHA256SUMS.txt**, recording source revisions, artifact hashes, checks and limits.
Open a specific versioned release to keep those references fixed; `latest` follows
new releases.

- [Latest qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/latest/download/QUALIFICATION.json)
- [Latest archive checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/latest/download/SHA256SUMS.txt)
- [All published versions](https://github.com/bkrabach/amplifier-smart-tool-reach/releases)

## Read the evidence in scope

Match the receipt's source and artifact hash to the package you use. Source tests,
installed-package checks, native CI and physical-device acceptance describe
different environments. Discovery or a successful tool call alone does not prove
that desktop input reached its intended target. Reused evidence retains its
original identity and states what remained unchanged.

Qualification records conditions, observed outcomes and untested routes. OS grants,
interactive-session requirements, browser support and calling-host compatibility
still apply; see [usage](USAGE.md) and [agent setup](AGENT_SETUP.md). A release receipt
is fixed when published. Later device checks or investigations do not retroactively
change what it tested.

## History

- [0.1.2 qualification and follow-up acceptance](qualification/0.1.2.md), including
  limitations and investigations recorded at that time.
- [0.1.1 immutable release receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.1.1/QUALIFICATION.json).
- [0.1.0 qualification](qualification/0.1.0.md).

Historical limitations describe those versions and test conditions. Current release
evidence belongs to the selected release above. Private credentials, device
addresses, captures and full operational logs remain outside this repository.
