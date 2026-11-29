# Using Reach

Start the installed companion on each target device. It opens a local dashboard.
The helper can control that device; a caller connects to a particular helper.
A container or WSL caller connects to its parent host exactly as it would another
device. Reach does not assume that the caller's desktop is the target desktop.

## Workspace and settings

**Workspace** shows the windows and browsers available on the device. Choose one
and select **View**, or **Open browser** to create a separate browser and view it
immediately. Refresh keeps your current selection. **Close view** leaves work
running; it does not close the app or browser.

**Settings** holds pairing, connected apps and device details. On a Mac, unfinished
access setup appears above either page and updates as permissions are granted.
Browser work remains available during native setup.

**Stop all** stops automation across this device and stays available on either
page. **Resume automation** clears that device Stop. A separately stopped window
has its own **Resume this window** button; other stopped windows stay stopped.

## Install the library from Git

Downloadable helpers include their runtime. For Python imports and scripts, use
the repository's locked environment:

```sh
git clone https://github.com/bkrabach/amplifier-smart-tool-reach.git
cd amplifier-smart-tool-reach
uv sync --frozen
uv run --frozen reach --help
uv run --frozen python your_script.py
```

`uv sync --frozen` uses `uv.lock`, including the tested source revisions of Agent
and its dependencies. A general wheel install or `uv tool install git+...` does
not inherit the project's lock and dependency overrides. This version supports
the locked Git environment and packaged executables. Source archives also carry
the lock for reproducible builds; a wheel alone is not a locked installation.

Run `git pull --ff-only` followed by `uv sync --frozen` to update a branch checkout.
For a checkout pinned to a release tag, select the intended newer tag first.
The examples below use `reach` directly; Git users can prefix each command with
`uv run --frozen`, or activate their checkout's `.venv`.

## Connect and discover

In **Settings**, select **Get pairing code**, then **Copy connection details** to
share the address, one-use code and certificate fingerprint with your agent or
device. **Command-line setup** contains the equivalent command. Use `--device
NAME` before `pair` to save several devices:

```sh
reach --device laptop pair https://HOST:7332 --code CODE --fingerprint FINGERPRINT
reach --device laptop call system.info
reach --device laptop call system.capabilities
reach --device laptop call desktop.targets
```

Use a reachable LAN or Tailscale address if the displayed hostname does not
resolve from the caller. Reach has no hosted relay. Pairing gives the caller
access as the target OS user, including files and processes. Connected callers
can be removed in the dashboard; revocation applies to subsequent requests on
existing connections too.

In Python, `Reach(device="laptop")` uses that saved connection. `Engine()` embeds
the same operations locally without a network helper. Call `Engine.close()` when
finished. Closing a client object is not a request to close the target's desktop.

## Targets, actions and results

Pass the returned target object, or its ID, back to the same helper. Native
window IDs include process/session identity; page IDs belong to their connected
browser. Re-list when a target disappears. Never substitute the current foreground
window for a missing target.

Ordinary commands return JSON. A mutation has `request_id`, `device_id` and
`result`; observations return their data directly. A successful key dispatch
is not proof that the app did what was intended. Observe the effect.

```python
from reach import Reach
r = Reach(device="laptop")
targets = r.call("desktop.targets")
print(targets)
target_id = "COPY_THE_INTENDED_TARGET_ID"
target = next((item for item in targets if item["id"] == target_id), None)
if target is None:
    raise SystemExit("List targets again and select the intended window ID.")

before = r.call("desktop.observe", {"target": target})
shortcut = "cmd+l" if r.call("system.info")["platform"] == "Darwin" else "ctrl+l"
r.call("desktop.action", {
    "target": target, "action": "keys", "params": {"keys": shortcut}
})
after = r.call("desktop.observe", {"target": target})
```

Choose the window and shortcut for the intended task; the example shortcut opens
the address bar when the selected window is a browser.

Native shortcuts use the platform's names: macOS `cmd+=`, Windows `ctrl+plus`,
Linux X11 `ctrl+plus`. Pointer coordinates are relative to the selected window:
macOS uses logical points, Windows and X11 use their reported pixel geometry.
Use observation geometry to map screenshot pixels correctly on high-DPI displays.
Platform capabilities list supported native actions and current permission limits.

Prefer background or private-session actions when they meet the task. Native input
may bring the selected window forward and leave it there. Each call releases held
input and its action lock; human activity still yields work and Stop stays stopped.
To return to another window deliberately, select it and call `desktop.action` with
`window_focus` on macOS or `focus` on Windows/X11.

Browser operations use CSS viewport coordinates or selectors/references. Examples:

```python
page = r.call("browser.open", {"url": "https://example.com"})["result"]["target"]
r.call("browser.action", {"target": page, "action": "query", "params": {}})
r.call("browser.action", {
    "target": page, "action": "keys", "params": {"keys": "Control+Home"}
})
r.call("browser.close", {"target": page})
```

### Browser selection

Microsoft Edge is Reach's preferred browser on Windows, macOS and Linux x64. With no
explicit browser option, `browser.open` checks standard Edge installation locations
on the **target device** and uses a separate Reach profile. It leaves personal
browser profiles alone. If Edge is unavailable, it selects Playwright Chromium
and reports the fallback in the result. Linux ARM64 targets use Chromium:
[Microsoft's current Edge release catalog](https://edgeupdates.microsoft.com/api/products?view=enterprise)
provides Linux x64 packages, with no Linux ARM64 build.

Install Edge from [Microsoft's download page](https://www.microsoft.com/edge/download).
Then run `reach setup browser` on that device: it reuses detected Edge without a
download. If Edge is absent, the command explains that it is installing Chromium
for Reach. It does not install Edge or replace your existing browser.

To require Edge and fail if it cannot launch, select its channel explicitly:

```python
page = r.call("browser.open", {
    "url": "https://example.com", "channel": "msedge", "headless": True,
})["result"]["target"]
```

For an Edge installation outside the detected locations, pass its target-device
`executable_path` instead of `channel`. Explicit selections are honored without
silently substituting another browser. Reach uses Playwright's Chromium protocol
implementation for Edge; the engine name does not identify the launched browser.

On macOS, Reach-created browsers skip the startup application-bundle clone used
to preserve code signatures during staged browser updates. Reopen these browsers
after updating Edge or Chrome. Existing CDP sessions retain their launch settings.

`browser.connect` also accepts an existing Edge debugging endpoint through CDP,
the Chromium DevTools Protocol. Enable it for the intended browser/profile; Reach
does not copy a personal profile or silently start a substitute. A protocol key
is not native input into browser controls such as the address bar or menus.
`browser.close` closes the selected tab, including a tab attached through CDP.
To leave that tab running, close its dashboard view instead of calling
`browser.close`. Closing an embedded `Engine` disconnects borrowed browsers and
closes browsers that the Engine created.

## Yield, Stop and recovery

Conflicting human activity yields an operation. Calls wait briefly for idle and
then return `yielded` if still busy. If activity clears during the wait, the
result is `not_started` with code `reobserve_required` and a fresh observation;
the old input was not sent. Choose the next action from that view and send it
with a new request ID. The built-in agent does this within its task, without a
new approval. Observe fresh state before retrying a `yielded` call. Unrelated
private desktops and browser pages can continue.

The internal Agent also waits through sustained activity within its time/action
limits, without model calls while waiting. `control.wait_ready` provides that
nonmutating wait and fresh view to ordinary callers; it never replays an earlier
action. Pass the yielded result's Stop generations so a later Stop still cancels
the waiting work. An explicit Stop or an uncertain action outcome ends automatic
continuation.

`reach stop --scope TARGET_ID` is durable. `reach resume --scope TARGET_ID` is a
deliberate Resume and clears the current Stop for that target. No scope means
the whole device. An agent can deliver an explicit chat Resume through this same
method; no terminal interaction by the human is required. Resume does not clear
a newer Stop that arrived concurrently.

Keep a request ID when a connection is unreliable. A repeated completed request
returns its recorded result. For an uncertain request, inspect `operations.get`
and the app before starting a new request; arbitrary app effects are not atomic.

## Headless work

On Linux, `environment.create` with a stable `name` creates/reconnects a private
X11 desktop. View its windows through the dashboard. Detaching keeps apps alive;
`environment.close` explicitly ends them. The desktop shares the OS user's files
and network. A separate browser alone needs no desktop.

## Models on the caller

Optional `perform` and `decide` run Amplifier Agent in the calling Python or CLI
process. Configure the selected provider's supported environment variables or
credential store there, rather than on the remote helper. Ordinary operations
never call a model. This release implements typed decisions through Agent; it
does not include specialized decision-service connectors.

Put defaults in `models.json` in the caller's Reach state directory:

| Caller OS | Default state directory |
| --- | --- |
| macOS | `~/Library/Application Support/Reach` |
| Windows | `%LOCALAPPDATA%\Reach` |
| Linux | `$XDG_STATE_HOME/reach`, or `~/.local/state/reach` |

`REACH_STATE_DIR`, global CLI `--state-dir`, or Python `Reach(state_dir=...)` can
select another directory. Configuration precedence is explicit `config`, then
`REACH_PROVIDER` / `REACH_MODEL` / `REACH_REASONING_EFFORT`, then `models.json`,
then Agent defaults. A selected role or decision-purpose row overrides those
base values. Store credentials outside this JSON; model names below are placeholders.

```json
{
  "provider": "openai",
  "model": "YOUR_TASK_MODEL",
  "images": false,
  "roles": {
    "visual": {"model": "YOUR_VISION_MODEL", "images": true}
  },
  "decisions": {
    "readiness": {"model": "YOUR_DECISION_MODEL"}
  }
}
```

Python `perform(..., role="visual")` selects that role for the task; it does not
automatically switch roles between planning, writing and verification. Python
`decide(..., purpose="readiness")` selects that decision row. The CLI uses
`roles.planning` and `decisions.default`, falling back to base settings when those
rows are absent. A row can also override `provider` or `reasoning_effort`.
`images: true` sends observations as image parts during `perform`; the selected
provider/model must support them. `decide` receives the supplied JSON input and
does not capture or attach screenshots itself.

Explicit fallback models belong in the selected role or decision row as
`"fallbacks": [{"provider": "...", "model": "..."}]`. A task only tries a fallback
before any device call was dispatched. Ordinary explicit model selections are
not silently substituted.

For a linked helper and configured models, this is a complete Python script:

```python
import asyncio
import json
from reach import Reach

async def main():
    r = Reach(device="laptop")
    target = r.call("browser.open", {
        "url": "https://example.com", "headless": True,
    })["result"]["target"]
    try:
        task = await r.perform(
            "Read the page and report its title", target,
            limits={"max_seconds": 120, "max_actions": 10},
        )
        print(json.dumps(task))
        page = r.call("browser.observe", {"target": target, "screenshot": False})
        decision = await r.decide(
            {"kind": "predicate", "question": "Does this title identify an example page?",
             "input": {"title": page["title"]}},
            purpose="readiness", limits={"max_seconds": 30},
        )
        print(json.dumps(decision))
    finally:
        r.call("browser.close", {"target": target})

asyncio.run(main())
```

`decide` can also run independently on supplied data without pairing or starting
a helper. Supported kinds are `predicate`, `choice` (with a name-to-description
`choices` object), and `score` (with finite `minimum` and `maximum`).

Python `limits` is a separate argument, not a key inside `config`. Defaults are
120 seconds, 30 device calls and 4 nested decisions; keys are `max_seconds`,
`max_actions` and `max_decisions`. Observations and idle waits count as device
calls. CLI calls use these defaults; there are no CLI role, purpose or limit
flags in this release.

`perform` returns a report, action receipts, available usage and completion status.
The status reflects evidence gathered by the agent; verify task-specific outcomes
when stronger proof is needed. `decide` returns a typed predicate, choice or score.
Callers can reuse a decision while its input assumptions remain valid. Incomplete
CLI tasks exit nonzero and preserve their structured result.
In Python, check `task["status"] == "completed"` or
`decision["status"] == "answered"`; a returned report can describe partial,
uncertain, failed or inconclusive work. Preserve that report before deciding
whether to continue. Missing usage is unknown cost, not zero.
