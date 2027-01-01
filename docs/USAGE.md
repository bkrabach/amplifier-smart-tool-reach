# Using Amplifier Reach

Open the helper on the target device. Call it through the library, CLI or MCP.
A container or WSL caller connects to its parent host as an explicit device;
running inside a container does not grant access to the parent's desktop.

## Connect and discover

A same-account local caller uses private saved credentials automatically. Remote
callers pair once with the address, code and TLS fingerprint that **Connect an
assistant → On another computer** shows under its connection details:

```sh
amplifier-reach --device laptop pair https://HOST:7332 --code CODE --fingerprint FINGERPRINT
amplifier-reach --device laptop call system.info
amplifier-reach --device laptop call system.capabilities
```

An assistant on the same computer connects itself with
`amplifier-reach connect --name "ITS NAME"`; see
[agent setup](AGENT_SETUP.md#an-assistant-on-the-same-computer). An assistant on
another computer runs the same command with `--to`, `--code` and `--fingerprint`
from the message the person hands it; see
[agent setup](AGENT_SETUP.md#an-assistant-on-another-computer).

Where a shell's quoting would damage JSON parameters, `call METHOD --params -`
reads them from standard input:

```sh
echo '{"url": "https://example.com"}' | amplifier-reach call browser.open --params -
```

Select **Observe only**, **Browser only** or **Full computer use** when creating the code. A caller
can request a narrower mode during pairing, never a broader one. Browser only exposes browser
capabilities; full computer use includes native input, files and programs. Browser
only is not an OS sandbox: logged-in websites retain their own power and access.
You can change any connected assistant's access mode in place from the **Assistants**
card in the web dashboard, via `amplifier-reach links update --link-id ID --access-mode MODE`
(from a full-computer connection), or via `links.update` without disconnecting or re-pairing.
Connected assistants can inspect their own link with `links.self`, and when
**Allow connected assistants to change their own access (including full computer use)**
(`links.settings`, off by default) is enabled, any connected assistant can switch its own
access mode and name in place by calling `links.update` without `link_id` (or
`amplifier-reach links update --access-mode MODE` on its own connection).
Removing a link rejects its subsequent requests, including existing connections.

All network requests, including loopback and HTTP MCP, require credentials.
Remote listeners require TLS. Local HTTP uses private same-account credentials,
Host/Origin checks and no forwarding trust. An SSH tunnel encrypts the wire but
does not authenticate other local clients: keep the bearer credential private.
A TLS endpoint remains available when local encryption is wanted.

A caller allows ten seconds for a helper to answer a new connection. Within them
it makes several attempts: one that gets no answer is given up, and the next uses
a new connection. That cannot repeat a request, because nothing has been sent yet.
A refused connection is reported without another attempt.

## Check an installation

When a command behaves unlike the version you installed, ask one question:

```sh
amplifier-reach diagnose
amplifier-reach --device laptop diagnose
```

The report names the program that is running and its state folder, lists every
`amplifier-reach` on PATH and every `reach` (the tool's earlier name) with its
version, and shows what the selected connection reaches: the helper and its
version, the boot identity, native desktop readiness and the route. Each finding
has a `repair` that leaves pairings and settings where they are. A program of
another version that a typed name would run is a `problem`; one further down PATH
is a `note`. The command exits nonzero when a finding is a problem. It starts and
changes nothing; it runs each program it finds on PATH with `--version` only.

Starting a helper prints one line of JSON for programs, with `running` and the
`dashboard_command`, and one sentence for the person at the device. If no
dashboard appears, that command opens it.

## Targets, actions and results

Use returned target identities; do not substitute the foreground window when a
target disappears. Observations include geometry and work references. Mutations
return a receipt with `request_id`, `device_id` and `result`. Inspect the effect:
a delivered click or completed model turn does not establish application success.

```python
from amplifier_reach import AmplifierReach

computer = AmplifierReach(device="laptop")
opened = computer.call("browser.open", {"url": "https://example.com", "headless": True})
page = opened["result"]["target"]
try:
    observation = computer.begin(page)
    result = computer.batch([
        {"method": "browser.action", "params": {
            "target": page, "action": "query", "params": {}}},
        {"method": "browser.observe", "params": {"target": page}},
    ], work=observation["work"])
    print(result)
finally:
    computer.call("browser.close", {"target": page})
```

Batches preserve each completed, uncertain and skipped step. They stop dependent
work after failure and do not promise rollback. Preserve request IDs for lost
responses: `operations.get` reads the earlier receipt (persisted receipts strip
raw screenshot `base64` bytes and mark `"omitted": "not_persisted"`, while live
responses retain the image). Repeating a completed ID returns that result; it is
not a new operation. Inspect uncertain effects before choosing a new action.

`desktop.observe`, `browser.observe`, and `browser.action` `screenshot` accept
an optional `detail` hint: `"fast"` returns a compact 1×/≤1440px JPEG (or JPEG
on visible-tab browser routes) for rapid navigation and verification loops;
`"inspect"` (default) returns full-resolution PNG. `desktop.observe` and
`browser.observe` also accept `settle_ms` (`0..5000`), a cancellable UI settle
wait useful on the final step of `operations.batch`. When a macOS pointer action
sees that a window resized, closed, or became occluded before any input was
emitted, Reach returns `stale_observation` (`effect: "none"`) with a fresh
observation and updated `target` so the caller can replan without re-approval.

`Engine()` embeds the same library locally; call `Engine.close()` when finished.
`Amplifier Reach` connects to a persistent helper. Closing the control panel leaves the target
running. `browser.close` closes the selected tab, including a borrowed tab.
A separate browser that `browser.open` started ends when its last page closes,
and its profile folder is removed with it. A browser that still has a page when
the helper stops ends with the helper. Its profile folder is removed by
`Engine.close()` and by a helper stopped with Ctrl-C. A helper that is terminated
leaves the folder under `browsers/` in its state folder; the next helper or
`Engine` that starts a browser on that state folder removes it. Folders that
earlier versions left there stay, and can be deleted while no helper is running.

## Programs and background jobs

`process.run` runs a program and waits for it, up to its `timeout`. At the timeout
the program is ended and the error carries the output written so far.

For work that may outlast one call, start a background job. The request ID you
supply is the job ID. Repeating it with the same arguments returns that job's
current state and never runs the program a second time, so a lost response is
safe to repeat:

```sh
amplifier-reach --device laptop call process.start --request-id nightly-build \
  --params '{"argv": ["make", "all"], "cwd": "/home/me/project"}'
amplifier-reach --device laptop call process.wait --params '{"job": "nightly-build", "timeout": 60}'
```

```python
computer = AmplifierReach(device="laptop")
computer.start_job(["make", "all"], cwd="/home/me/project", request_id="nightly-build")
for piece in computer.follow_job("nightly-build"):
    print(piece["stdout"], end="")
print(piece["status"], piece.get("returncode"))
```

The job runs on the device, outside the helper. It keeps running when the caller
disconnects and when the helper stops or is updated. Connect again, from any
full-computer caller, and continue from the last offsets you received:
`process.wait` and `process.output` return `stdout_offset` and `stderr_offset` for
the next call. `process.list` finds jobs whose ID you no longer have.

| Status | Meaning |
| --- | --- |
| `starting`, `running` | The program has not ended. |
| `completed`, `failed` | It ended; `returncode` is its exit status. `failed` without a `returncode` means it could not be started. |
| `cancelled` | `process.cancel` or an Interrupt ended it. |
| `interrupted` | The device restarted before it finished. Output saved before the restart is kept. |
| `unknown` | Its runner ended without recording a result. The program may still be running; the message names its process ID. |

`interrupted` and `unknown` are never reported as a completion. Inspect what the
program did before starting it again under a new request ID.

`process.cancel` ends the program and the processes in its group. A device
Interrupt cancels every running job; an Interrupt of scope `task:ID` cancels the
jobs started with that `task`. The Interrupt returns at once and lists those jobs;
each reports `cancelled` moments later. An `unknown` job cannot be cancelled,
because nothing is left that could end its program.

A program that moved itself to another session or group is not followed. On
Windows, cancellation is a forced end of the process tree. Ending the helper by
itself leaves its jobs running; ending the helper's whole process tree on Windows
(`taskkill /T`) ends its jobs too, and they then report `unknown`.

Output is read as UTF-8 text, with other bytes replaced. Each state also names the
two output files (`stdout_path`, `stderr_path`); read one with `files.read` for
its exact bytes. Output is written straight to those files and is not capped, so
cancel a job that writes without end. A job's record is flushed to disk when it
changes, and its output every five seconds and when the program ends, so a power
loss costs at most the last seconds of a running job's output. Ended jobs and their output are kept for
seven days, or until `process.remove`.

On the device, the dashboard lists the programs running in the background with
their command lines and a Stop button for each. Interrupt stops them all.

## After a restart or a lost helper

`system.info` reports `boot_id`, a value that changes when the device restarts and
never while it keeps running, and `helper_started`, the time this helper process
began. Together they tell a restarted device from a restarted helper.

A restart request is not a restart. Whatever your caller runs to restart a
device returns once the request is accepted, or loses its connection. Keep the
boot identity first, then wait for evidence:

```sh
amplifier-reach --device laptop call system.info        # keep boot_id
amplifier-reach --device laptop call process.run --params '{"argv": ["shutdown", "/r", "/t", "0"]}'
amplifier-reach --device laptop wait --since BOOT_ID --timeout 600
```

```python
before = computer.call("system.info")
computer.call("process.run", {"argv": ["shutdown", "/r", "/t", "0"]})
report = computer.wait(since=before, timeout=600)
```

`wait` polls the helper for at most `timeout` seconds, lets an attempt that is
under way finish, and keeps four facts apart:

| Field | Meaning |
| --- | --- |
| `helper` | `reachable`: the helper answered this caller. `started`: when that helper process began. |
| `boot` | `changed` is `true` only when the helper answers from a different boot than `since`, `false` when it answers from the same boot, and `null` when that is unknown. |
| `desktop` | `ready` is `true`, `false`, or `null` when the helper cannot establish it; `issues` says why. |
| `route` | When nothing answers: `refused` (the route's last hop is up and nothing listens there), `no_answer` or `name_not_found`. |

`status` is `ready`, `unreachable`, `not_restarted`, `restart_unknown`,
`desktop_not_ready`, or the error code of a helper that refused this caller. The
CLI exits nonzero unless it is `ready`. Add `--require-native` to wait for a ready
native desktop as well.

When the helper does not answer, Amplifier Reach does not guess. From the caller it cannot
tell a device that is off or still starting from one that waits for sign-in or
one whose helper is not running. A refused connection shows only that the last
hop of the route is up; through a tunnel, that hop is the tunnel.

The helper starts when its user starts it. To have sign-in start it, opt in on
the device:

```sh
amplifier-reach installation autostart --enable --remote
amplifier-reach installation autostart            # status
amplifier-reach installation autostart --disable
```

The entry belongs to the signed-in user and needs no administrator rights. It
runs the same quiet start as `installation ensure`, on its default port and on
the same state folder, so the device identity, pairings and settings stay as
they are. A user has one entry: `--enable` points it at this program and state
folder, and `--disable` removes it whichever installation wrote it, also after
that program is gone. The status says whether the entry starts this program on
this state folder (`current`) and whether it also opens the remote listener
(`remote`). Signing in is still the person's step: until someone signs in,
`wait` reports `unreachable`.

- **Windows** uses the user's Run key. A command longer than the 260 characters
  Windows allows there is refused with `unsupported_path`. Windows starts a
  user's sign-in entries one after another, so on a machine with several the
  helper can come up minutes after the sign-in: almost four minutes where it
  was the eighth entry after a restart. Give `wait` a timeout that allows for
  that before treating the helper as missing.
- **macOS** uses a per-user launch agent that opens the installed app quietly.
- **Linux** uses the desktop session's autostart folder when the user has a
  desktop session (asked of logind, so it also works over SSH), and otherwise a
  systemd user unit. An entry that exists keeps its place; disable and enable
  again to move it. A path with a line break is refused with `unsupported_path`,
  and so is one with a backslash, dollar sign or backtick in a desktop session,
  because desktop sessions do not read those alike.

Windows (Startup apps) and macOS (Login Items) each have their own switch that
can turn a sign-in entry off. Amplifier Reach does not read those switches: if the helper
does not come back after sign-in although the status says `enabled`, look there.

## Existing Edge profiles and browser investigation

On Windows, `browser.extension.load` connects one Edge profile without anyone
clicking through Edge: give it the `profile_directory` of a profile that
`browser.profiles` lists as discovered, or press **Set up** beside that profile
on the first screen. It uses the device's screen for a few seconds, yields to
the person and stops on Interrupt. Its result is `connected`, or `not_finished`
with what remains to be done by hand.

```bash
amplifier-reach --device desk call browser.extension.load --params '{"profile_directory":"Default"}'
```

Elsewhere, run `amplifier-reach setup extension` on the target. It stages the bundled
companion and registers its native messaging host. Load that folder in each
chosen Edge profile using the supported **Extensions → Developer mode → Load
unpacked** flow. An authorized native agent can operate those visible controls.
No store publication, personal profile copying or browser restart is required.
Verify the profile handshake with `browser.profiles`; files on disk alone do not
mean it is connected. See [agent setup](AGENT_SETUP.md).

`browser.profiles` distinguishes discovered installation metadata from connected
runtime profiles, and gives every row a `name`: what a person calls the profile.
A listed profile goes by Edge's name for it. A connected one goes by the label
the person gave it in the extension's options, else by Edge's name, else by the
account its own browser reports, and connected profiles that nothing tells apart
are numbered. The companion cannot tell which Edge profile it is in. Where the
helper can read Edge's profile folders it finds the profile that holds each
connected companion, however it was loaded: the discovered row then carries
`companion` and the connected row carries `edge_profile`. macOS does not let the
helper read those folders, so there a connected profile is named by its account
or by the person's label. The accounts of profiles that are only listed are not
read. `browser.targets` includes connected tabs. The extension uses
background browser APIs where possible and attaches the debugger only for
capabilities that need it. The browser may show its own debugging indication while
attached. One operation interface reports the route, document and available data.

The browser refuses debugger access to a tab that holds another extension's frame,
such as a password manager's inline menu on a sign-in field. Capabilities that
need the debugger then return `debugger_blocked` for that tab. Reading, querying
and selector or ref input do not need it and keep working there.

The browser holds pointer input for a hidden page: a background tab, or a tab whose
window is minimized or fully covered. Coordinate and trusted clicks, hovers, drags
and wheel scrolls return `page_hidden` there and send nothing. Element actions by
ref or selector, typing and keys still work, and the same pointer input works once
the page is shown with `tab_activate` or `window_update`.

Inventory includes tabs/windows/groups, lifecycle, profile history, bookmarks,
reading list, top sites and sessions. Capture and investigation include DOM/text,
forms, scroll, frames, storage, selected cookies, screenshots, MHTML, downloads,
network, console and errors. Consult `system.capabilities` for exact action names
and schemas. Archives support ordinary conversion and cataloging.

Inventory does not activate, refresh or wake a tab. A discarded renderer's lost
memory cannot be recovered. Captures distinguish live, retained and newly fetched
content; diagnostic collection records when it began and any missing or evicted
data. Capture valuable state before navigation or refresh. A stale document or
reference requires fresh observation, not input into a replacement page.

### Browser selection

`browser.open` creates a separate browser/profile, preferring installed Microsoft
Edge. If Edge is unavailable it explicitly reports Playwright Chromium. Linux
ARM64 may use that fallback. `amplifier-reach setup browser` reuses Edge or installs
Chromium. Selecting `channel: "msedge"` requires Edge without silent substitution.
Custom executables and launch arguments require full computer access.

`browser.connect` supports a deliberately enabled CDP endpoint. Protocol keys
inside a page are not native keys in browser chrome. For real menu/zoom shortcuts,
full-computer callers select the corresponding native window and use native input.
A browser-only connection cannot take that fallback. Missing native grants remain
an actual OS limitation, not a reason to silently imitate the requested action.

## Native control and coexistence

Select a window from `desktop.targets`, observe it, then use `desktop.action`.
Capabilities report available actions, permissions and platform-specific units.

Native typing goes to the OS-focused control inside the selected window. A
browser-protocol click or reported page focus does not prove native keyboard
focus. Establish focus on the intended field, using a scoped native click when
needed, and independently read back the result after typing.

Native coordinates are relative to the selected target: Mac logical points,
Windows and X11 reported pixels. Use observation geometry when mapping image
pixels, crops and resized model images. Mouse modifiers, click count and drag
paths remain atomic; unsupported semantics return a remedy instead of guessing.

Prefer background APIs and private environments. Native input may need foreground
focus. Human keyboard/mouse activity yields conflicting input; unrelated work
continues. `control.wait_ready` waits without replaying input, returns a fresh view,
and lets an agent retry without another human approval.

**Interrupt** cancels active and queued work and releases held input. It creates
no persistent stopped state. The next attempt obtains a fresh observation/work
reference after idle; old work references cannot revive. Pass that reference as
`work` with each later action. An action sent without it is refused once with
`reobserve_required` and returns the current view and reference. A browser profile
or sleeping tab has no page to view; its refusal carries the reference and an
`observation_error`, so listing the profile or closing that tab still proceeds. `stop` is a compatibility
spelling and `resume` is a compatibility no-op. An uncertain effect still needs
readback. Update/restart fences earlier work even though new work may proceed.

The dashboard and native menu/tray/panel show activity and offer Interrupt.
Indicators do not overlay target content or steal focus. A headless/private Linux
desktop needs a panel host to display a panel indicator; the dashboard remains
available. A private desktop shares the OS user's files and network, not a security
boundary.

## Headless work

A headless browser needs no desktop. For native Linux applications, install the
listed prerequisites with `amplifier-reach setup linux-desktop`, then call
`environment.create` with a stable `name`. Detaching retains apps;
`environment.close` explicitly ends that desktop and its apps. Native Linux uses
X11; do not infer arbitrary Wayland support. Existing native apps need a signed-in
session. Unlocking unattended machines is not part of this release.

## Models on the caller

Direct operations never use a model. `perform` uses Amplifier Agent over those
same operations; `decide` independently returns a predicate, choice or score.
Configure provider credentials on the caller. Put model defaults in its private
`models.json`, or pass `config` explicitly:

```json
{
  "provider": "openai",
  "model": "YOUR_VISUAL_MODEL",
  "roles": {"visual": {"model": "YOUR_VISUAL_MODEL"}},
  "decisions": {
    "readiness": {"backend": "openai-decisions", "model": "YOUR_DECISION_MODEL"}
  }
}
```

Explicit configuration overrides environment defaults, then `models.json`, then
Agent defaults. A selected role/purpose row overrides base values. The CLI uses
`roles.planning` and `decisions.default`. Screenshots are actual image parts by
default; the provider/model must support them. Set `images: false` only for an
intentionally text-only task. Provider action adapters preserve versioned action
semantics and return ordered partial results for external model callers too.

```python
import asyncio
from amplifier_reach import AmplifierReach

async def main():
    computer = AmplifierReach(device="laptop")
    page = computer.call("browser.open", {"url": "https://example.com"})["result"]["target"]
    try:
        result = await computer.perform("Read the page title and verify it", page,
                                        role="visual", task_id="example-title")
        print(result)
        answer = await computer.decide({
            "kind": "choice", "question": "Which action saves?",
            "choices": {"save": "Save changes", "cancel": "Discard changes"}})
        print(answer)
    finally:
        computer.call("browser.close", {"target": page})

asyncio.run(main())
```

There is no default total time, action or decision cap. Callers may explicitly
supply `limits={"max_seconds": ..., "max_actions": ..., "max_decisions": ...}`.
Durable `task_id` resumes Agent session continuity; supported provider compaction
retains tool and thinking blocks. It does not authorize replay of uncertain work.

The native fast-decision backend is explicitly selected; unsupported combinations
fail with a remedy. Decisions do not mutate devices. Cache reuse requires matching
input/evidence and is invalidated by mutations. Fresh calls, reuse and unknown
costs are reported separately. Inspect `status`: an incomplete result retains
partial evidence and CLI exits nonzero. A report is not stronger than its observed
application evidence.
