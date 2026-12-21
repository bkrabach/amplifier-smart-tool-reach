# Connect your agent

Amplifier Reach is a standalone Smart Tool. Use its ordinary library, CLI or MCP
adapter from an agent or another application. The optional
[Amplifier Reach skill](../skills/amplifier-reach/SKILL.md) helps an agent discover the installed
interface. No Amplifier installation is needed.

## 1. Start Amplifier Reach on the target

[Install Amplifier Reach](../README.md#install) on the device you want to control and open
it. For a source install, run `uv run --frozen amplifier-reach serve --open --remote`.
The dashboard guides native screen access setup. Browser control can work while
native permissions are still being configured.

Keep this helper running: it holds the browser sessions and native targets. A
container or WSL caller reaches a helper on the host or another device; it does
not gain the parent device's desktop by running Amplifier Reach inside the container.

## 2. Connect from the caller

### An assistant on the same computer

Run one command with the installed program and follow what it prints:

```sh
amplifier-reach connect --name "Codex CLI"
```

`--name` is the assistant's own name. The command gives that assistant its own
link under that name, which the person sees and can disconnect without affecting
anything else, and starts the helper quietly if it is not running. It then prints
the exact command for this installation, the MCP entry, a shell route that needs
no registration, and how to work. Running it again for the same name reuses the
link. The link's credential is written only to a private file in the
installation's state folder. Add `--access-mode browser-only` for a browser-only
link, or `--json` for the same facts as JSON.

A person who would rather hand this to the assistant can copy a ready message:
**Connect an assistant** on Amplifier Reach's first screen shows it, already
copied, and `amplifier-reach connect --prompt` prints it. It names this
installation's program.

### An assistant on another computer

On the computer to be used, the person chooses **Connect an assistant → On
another computer**, picks what the assistant may use (the browser only, or
everything), and hands over the message it shows. The message says where to get
Amplifier Reach when it is not installed where the assistant runs, and carries
one command:

```sh
amplifier-reach connect --name "Codex CLI" --to https://ADDRESS:7332 --code CODE --fingerprint FINGERPRINT
```

`--to` takes one or more addresses of that computer and uses the first that
answers. The code works once and for fifteen minutes; a new message ends the
code of the one before. The command gives the assistant its own link on that
computer, named after the assistant and the computer it runs on, writes the
credential to a private file in this installation's state folder, and prints
the same guide as for a local assistant. No helper needs to run where the
assistant is. `system.remote_prompt` returns the same message to a
full-computer caller. It is refused with `remote_access_off` while the computer
accepts no connections from other computers.

### Another device or account

Install the CLI or locked source checkout on the machine running your agent. A
local caller under the same OS account can also use the running helper's saved
local connection directly (`--local`). For another device or account, open
**Connect an assistant → On another computer** on the target and use its
connection details on the caller:

```sh
amplifier-reach --device laptop pair https://HOST:7332 --code CODE --fingerprint FINGERPRINT
amplifier-reach --device laptop call system.info
amplifier-reach --device laptop call system.capabilities
```

Replace the address, code and fingerprint with the target's values. Select browser-only or full-computer access in that dialog; each choice makes a new code. Pairing cannot exceed that scope. Use the
reachable LAN or Tailscale address. Pairing saves the link on the **caller**; run
the agent with that same OS account and Amplifier Reach state directory. Treat the pairing
code and saved credentials as private. See [connection behavior](USAGE.md#connect-and-discover).

The commands use `amplifier-reach` for readability. Downloads do not necessarily put it on
PATH. Use the full executable path, or prefix commands in a source checkout with
`uv run --frozen`:

| Installation on the caller | CLI executable |
| --- | --- |
| macOS app | `/Applications/Amplifier Reach.app/Contents/Resources/runner/amplifier-reach` (adjust if installed under your home Applications folder) |
| Windows extracted archive | `C:\path\to\reach\amplifier-reach.exe` |
| Linux extracted archive | `/path/to/amplifier-reach/amplifier-reach` |
| Source checkout, macOS/Linux | `/path/to/amplifier-smart-tool-reach/.venv/bin/amplifier-reach` |
| Source checkout, Windows | `C:\path\to\amplifier-smart-tool-reach\.venv\Scripts\amplifier-reach.exe` |

On macOS, `Contents/MacOS/Amplifier Reach` launches the app; use the CLI path above for
commands and MCP. Keep the complete downloaded folder or app together.

## 3. Choose the calling interface

### MCP over stdio

Amplifier Reach's `mcp` command defaults to **stdio**. The agent host must be able to launch
the executable on the caller. For an HTTP-only host, use the next section instead.

In an agent host that accepts stdio `mcpServers` configuration, use an absolute
executable path on the **caller**:

```json
{
  "mcpServers": {
    "amplifier-reach-laptop": {
      "command": "/absolute/path/to/amplifier-reach",
      "args": ["--device", "laptop", "mcp"]
    }
  }
}
```

For the authenticated local helper, use `"args": ["--local", "mcp"]`. Without `--local`, a saved default may select another device. Replace the
command with the actual path from the table. JSON Windows paths need escaped
backslashes, for example `"C:\\Tools\\reach\\amplifier-reach.exe"`. Hosts with another
configuration format need the equivalent command and argument list. There is no
shell expansion: use a full path rather than `~`, and keep paths with spaces in
one JSON string.

Amplifier Reach's default state directory is `~/Library/Application Support/Amplifier Reach` on
macOS, `%LOCALAPPDATA%\Amplifier Reach` on Windows and
`${XDG_STATE_HOME:-~/.local/state}/amplifier-reach` on Linux. If you paired using a custom
directory, add `"--state-dir", "/absolute/path/to/state"` **before** `"mcp"` too.
Existing installations reuse their legacy state directory when present. Keep that directory private and persistent; it contains the device credentials.
Each named MCP entry selects one saved device. Configure another entry for
another device.

### MCP over HTTP

For an HTTP-only host, run Amplifier Reach's adapter on the **agent's machine**, using the
same saved connection that already passed `call system.info`. Create a private
random token file once. On macOS or Linux:

```sh
(umask 077; openssl rand -hex 32 > "$HOME/.amplifier-reach-mcp-token")
amplifier-reach --device laptop mcp --http --token-file "$HOME/.amplifier-reach-mcp-token"
```

On Windows PowerShell, use a private folder in your user profile:

```powershell
$tokenPath = Join-Path $env:LOCALAPPDATA 'Amplifier Reach/mcp-token'
New-Item -ItemType Directory -Force (Split-Path $tokenPath) | Out-Null
$bytes = New-Object byte[] 32
$rng = [Security.Cryptography.RandomNumberGenerator]::Create()
$rng.GetBytes($bytes)
$rng.Dispose()
[IO.File]::WriteAllText($tokenPath, [Convert]::ToBase64String($bytes))
& 'C:\path\to\reach\amplifier-reach.exe' --device laptop mcp --http --token-file $tokenPath
```

Keep the adapter running. Register **`http://127.0.0.1:7333/mcp`** in the host,
with an `Authorization: Bearer TOKEN` header whose value comes from its secret
store and matches the token file. Do not put the token in committed configuration
or ordinary logs. The adapter prints its URL and selected device, never the token.
Use `--port` for another port; add global `--state-dir PATH` before `mcp` if needed.
A container's loopback is its own network namespace: run the adapter where the
agent can reach it, or expose it with `--host ADDRESS --tls` and trusted HTTPS.

The adapter forwards through the saved Amplifier Reach connection, including its pinned
TLS identity. It can connect to an older helper that has the ordinary device API.
It does not start another device helper or change the selected device. Rotating
or deleting the token file rejects subsequent requests; revoking the target's
paired link rejects subsequent device operations.

A current Amplifier Reach helper also serves **`/mcp`** directly on its existing listeners,
using the same paired Bearer credential as its device API. Its usual remote URL
is `https://HOST:7332/mcp`; port 7332's base URL is not an MCP endpoint. A generic
MCP host must trust that HTTPS certificate itself. The caller-side adapter avoids
changing the host's TLS trust by using Amplifier Reach's existing pinned connection.

HTTP uses the 2025 Streamable HTTP protocol (2025-03-26, 2025-06-18 or 2025-11-25),
with JSON responses and no persistent MCP sessions or SSE stream. A protocol
client sends `Accept: application/json, text/event-stream` and
`Content-Type: application/json`; subsequent requests include its negotiated
`MCP-Protocol-Version`. GET and DELETE return 405; stale session IDs return 404.
Every request requires authentication. Reconnecting never revives cancelled work. Stdio also retains 2024-11-05 negotiation for existing callers.

### Verify the connection

Both transports expose ordinary operation and interruption tools:

| Tool | Purpose |
| --- | --- |
| `amplifier_reach_methods` | List ordinary operations and the selected device's capabilities. |
| `amplifier_reach_call` | Call one operation with its parameters and optional request ID. |
| `amplifier_reach_interrupt` | Cancel current/queued work in the selected scope (device by default). |

For a new `amplifier_reach_call`, omit `request_id`; Amplifier Reach generates a unique ID. Reuse a
returned ID only to recover that same operation after a lost reply. Fixed labels
or counters reused across sessions retrieve earlier recorded results, even if
their browser window has since closed. See [recovery semantics](USAGE.md#native-control-and-coexistence).

The caller adapter also exposes paid `amplifier_reach_perform` and
`amplifier_reach_decide`, using the same library implementation and caller provider
configuration. A helper's direct `/mcp` remains model-free and lists only the three
ordinary tools above. A decision can run without any helper connection.

Supply an application-owned `task_id` to MCP `amplifier_reach_perform` or
`amplifier_reach_decide`, then interrupt `task:ID` on the same caller connection.
The connection accepts Interrupt while model tools are pending. Perform also
observes interruption sent by another caller through its helper; device-free
decisions live only in their original caller process. A scoped interruption leaves
other tasks running. There
is no default total task limit. Saturation returns `caller_busy` without queuing
future input; wait or interrupt before submitting fresh work. Interrupt reports
local cancellation separately from confirmed device interruption. It cannot undo
an effect already delivered, and a lost helper connection leaves that effect
uncertain. Retain calls, usage and errors from the original attempt.

The dashboard opens through an authenticated handoff; it is not an MCP App.

After the host connects, have **that agent** list Amplifier Reach's tools, call
`amplifier_reach_call` with `{"method":"system.info"}`, then call `amplifier_reach_methods`.
Check that the returned device is the intended one. This verifies the host can
actually call Amplifier Reach; saving JSON or finding the executable alone does not.
Native screen control may still need the target's OS permissions.

### CLI or Python

Agents with command execution can run `amplifier-reach --help`, then a capability's help,
and invoke it directly. Use `--device laptop` before the capability when choosing
a saved connection. For scripts and model-backed work, use the locked Python
environment and `AmplifierReach(device="laptop")`:

- [Ordinary operations and observed results](USAGE.md#targets-actions-and-results)
- [Natural-language tasks and typed decisions](USAGE.md#models-on-the-caller)

Direct control needs no model. Provider credentials for `perform` and `decide`
belong to the calling process, including the agent host if it launches the CLI.

## Handle the result

Select and retain an explicit browser or window target. Observe the requested
effect; a successful input dispatch alone does not prove the task succeeded.
Human activity yields conflicting work. Wait and observe again before choosing
the next action; ordinary activity does not need a new approval. Interrupt cancels current and queued work. After idle, obtain a fresh observation and work reference for the next attempt; no human Resume is needed. For an uncertain
action, inspect its receipt and current state before issuing different work.
See [recovery semantics](USAGE.md#native-control-and-coexistence).

| Symptom | Next step |
| --- | --- |
| Executable not found | Use the installed absolute CLI path and keep the entire distribution together. |
| `not_linked` | Start the helper or pair from the caller's account/state directory. |
| Connection fails | Confirm the helper is running and its copied address is reachable from the caller. |
| A native permission is missing | Open Amplifier Reach on the target and finish the setup shown there. |
| An existing Edge profile stays disconnected after the helper restarted | A companion from 0.3.0 or earlier does not reconnect by itself. Reload it, or switch it off and on, in that profile's `edge://extensions`. Later companions reconnect within about 30 seconds. |
| No tools appear in the agent | Check that host's MCP connection/error log; a skill file alone does not connect MCP. |
| Host accepts only HTTP MCP or rejects local programs | Run the authenticated HTTP adapter on the caller and register its `/mcp` URL and secret-backed header. |
| HTTP MCP returns 401 | Check the adapter token file or helper pairing; never put a device pairing code in the Bearer header. |
| HTTPS MCP certificate is not trusted | Use a certificate trusted by that host, or use the loopback adapter over Amplifier Reach's saved pinned connection. |

## Install on behalf of a person

Use existing access (SSH, remote shell or authorized native control) to inspect
the target OS/architecture, download its complete release asset, extract it in a
user-owned location and start it under the intended desktop account. Preserve an
existing state directory when updating. Do not start a second helper on that state.
For a machine without a signed-in desktop, use a headless browser or private Linux
desktop; unattended login is not implemented.

Call `system.capabilities` to discover missing prerequisites. Shared library
`setup.setup(component)` and CLI `setup browser|extension|linux-desktop` implement
setup once. Installer diagnostics go to stderr and the result to stdout. Agents
can perform routine visible setup rather than delegating commands to the person.
On macOS, `native.request_permissions` opens the exact native grant flow. OS consent
and browser-managed policy may require the actual user; do not report a grant
before the capability readback confirms it. On macOS 27.3 and later, Accessibility
may appear as **System & App Protection Override** in Privacy & Security; if Amplifier
Reach is not listed automatically, add it with `+` (use ⇧⌘G in the file picker to
reach a hidden folder).

macOS may also show a separate screen-access confirmation after setup. An agent
with existing authorized native access can use the supported system UI to handle
it. Identify the exact dialog and control, yield to human activity, then verify
both the dialog's disappearance and a successful capture. A failed application
window lookup does not by itself mean a person must intervene. If the available
OS controls genuinely require the person, ask only for that remaining action.

For existing Edge profiles, on Windows let Amplifier Reach do it. A person presses
**Set up** beside a profile on the first screen; an assistant with full computer
access calls `browser.extension.load` with the `profile_directory` that
`browser.profiles` lists for the profile. The helper then stages the companion,
opens one new Edge window in that profile, turns on Developer mode when it is
off, loads the staged folder through Edge's own Extensions page, waits for the
profile to connect and closes its window. It does this with its ordinary desktop
operations and no model: it waits while the person is using the computer, and an
Interrupt ends it. The screen must be unlocked. The result says `connected`, or
`not_finished` with the reason, the steps that remain and the folder; a window
left on the Extensions page is there for the person to finish in. The helper recognises
the page's switch and the folder picker by identifiers that do not depend on the
display language. "Load unpacked" has no such identifier, so with another display
language the helper switches Developer mode to see which buttons it adds.

On macOS and Linux, and wherever the result is `not_finished`, the steps are by hand:

1. Start the helper and run `amplifier-reach setup extension` on the target. It
   returns the stable extension folder and registers the per-user native host.
2. Open `edge://extensions` in the chosen profile, enable Developer mode, choose
   Load unpacked and select that folder. An authorized native agent can do this;
   no browser-store publication or unsupported preference-file edit is needed.
3. Call `browser.profiles` and verify the connected profile identity. Inspect an
   owned test tab through that profile without reloading it. Repeat only for the
   other profiles selected for access.
4. After updating staged files, reload the extension and verify reconnection.
   Keep its fixed identity and private state; do not remove a personal profile.

The companion's native host uses a separate browser-only credential, not the
helper's full-computer credential. Its registration is per OS user. A browser
policy that prohibits unpacked extensions is a real deployment constraint; a
full-computer agent may use ordinary native browser input instead. Browser-only
connections never gain that fallback.

A successful setup ends with an operation through the actual intended calling
host and an observed result. For example, have the agent open an owned test tab,
enter a unique value, submit it, read the result and close its tab. Where native
control is selected, exercise a native shortcut too. Keep credentials, device
addresses and captured user content outside source control.

## Reuse a helper from an application

The host uses public setup functions rather than importing native backends or
reading private connection files:

```sh
amplifier-reach diagnose
amplifier-reach installation inspect
amplifier-reach installation ensure
amplifier-reach installation autostart
amplifier-reach connections
amplifier-reach --local readiness
amplifier-reach --local manage --section profiles
```

`diagnose` is the first thing to run when something looks wrong: it reports the
program in use, other programs of its name on PATH with their versions, the state
folder, the connection and native readiness, each finding with a repair that keeps
pairings. `installation inspect` authenticates the selected local installation without
creating state. `ensure` serializes setup callers, reuses a healthy helper and
starts the installed helper quietly only if needed. It never replaces a revoked
identity, kills a borrowed process, updates an app, opens a browser, requests OS
grants, or enables remote listening implicitly. Add `--remote` explicitly when
starting a new helper that needs a remote listener. A Mac app must advertise
quiet-start support; an older installed app returns `needs_update`. A source
caller keeps its own Python environment. Startup timeout is a bounded readiness
check, not an automatic restart instruction. Unknown startup leaves its process
and diagnostic path available for inspection.

`--local` selects only the installation's authenticated local helper; it ignores
saved remote defaults. `connections` returns names, device IDs and access modes,
without routes or credentials. `readiness` reports connection, capability and
profile facts without input or capture. The library accepts `require_native=True`
and `profile_id=...`; missing or unknown native readiness is not ready. A ready
connection is not a verified target or proof of input. The read-only
`desktop.foreground` operation returns an exact current window target or
`available:false`; it never activates or captures a window. Capture explicitly
through `desktop.observe`. Linux callers may select an exact `display`; with no
current display Amplifier Reach never guesses a private desktop.

Create a separately revocable local integration link when the host needs its own
credential owner:

```sh
amplifier-reach installation link --name 'My integration' --access-mode browser-only --output-file /private/new-connection.json
```

The output file must not exist. Only the private file receives the credential;
stdout contains link identity and scope. Existing full-computer authority is
required. The operation preserves pending pairing codes and other links. A lost
response must be investigated through link inventory before creating another link.
The library equivalent is `installation.local_client().enroll(...)`; treat its
returned object as a secret. Consume that file using global
`--connection-file /private/new-connection.json` before `mcp` or another command,
or `AmplifierReach.from_connection_file(path, state_dir=caller_state)`. The host
need not read or construct Amplifier Reach's private saved-connection format. Keep its caller
session state separate from the borrowed helper. Browser extension setup refuses to overwrite a
registration owned by a different helper state directory.

`manage` returns a one-use URL for `workspace`, `profiles`, `access`, `connections`
or `settings`. Its fragment contains a 60-second ticket, not the durable bearer.
The dashboard consumes it once and removes it from history, then uses a 30-minute
session with the originating link's scope. Expiry, helper restart or revocation
rejects it. Browser-only links cannot open native-access or link-administration
sections. Do not log or publish these navigation URLs. A loopback URL must open
on that device; remote dashboard browsing still needs ordinary browser TLS trust.

The MCP caller exposes these same operations through `amplifier_reach_call` as
`caller.connections`, `caller.readiness` and `caller.handoff`. They are caller
operations and are not forwarded into the model-free device helper. The library
uses `AmplifierReach.connections()`, `.readiness()` and `.handoff(section)`.
`system.info.protocol` names the protocol and supported feature set. Callers reject
explicit incompatible protocol identities; legacy helpers may omit that field
and lack the new setup operations. Updating a borrowed helper belongs to its
installation owner.

## Embed the released caller without Python package resolution

`amplifier_reach.bootstrap` is a public, stdlib-only installer for an exact frozen
release. A distributor can select this module verbatim with its source revision,
checksum and MIT license, then call `install(manifest)` from its existing Python
3.12+ runtime. This does not import Amplifier Agent or install Python dependencies
into the enclosing application. Native installers can pass `asset=archive_path`
to assemble the same package offline.

The distributor supplies a manifest with `schema: 1`, a release `version`, full
`source_revision`, and a `platforms` map. Each platform entry names its immutable
HTTPS release `url`, published `sha256`, `bytes`, and relative `executable` path;
a Mac entry also identifies the relative `app` directory. Supported keys are
`linux-x86_64`, `linux-aarch64`, `windows-x86_64`, `windows-arm64`, `macos-x86_64`
and `macos-arm64`. Use the actual published archive checksums, not a moving latest
asset. `inspect(manifest)` reads a prepared installation without downloading.

Installation verifies the archive before safe extraction, preserves executable
modes and Mac bundle links, leaves out the archive entries that only carry Mac
extended attributes so that a signed application stays valid, and atomically
selects a versioned private caller cache. It returns executable/app paths. It neither activates a helper nor changes
an existing app, pairing, OS permission or browser registration. Quiet startup
and reuse remain `installation.ensure_running` responsibilities. A changed or
incomplete cache is preserved with a repair error rather than overwritten.
