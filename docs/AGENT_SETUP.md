# Connect your agent

Reach is a standalone Smart Tool. Use its ordinary library, CLI or stdio MCP
adapter from an agent or another application. The optional
[Reach skill](../skills/reach/SKILL.md) helps an agent discover the installed
interface. No Amplifier Unified installation is needed.

## 1. Start Reach on the target

[Install Reach](../README.md#install) on the device you want to control and open
it. For a source install, run `uv run --frozen reach serve --open --remote`.
The dashboard guides native screen access setup. Browser control can work while
native permissions are still being configured.

Keep this helper running: it holds the browser sessions and native targets. A
container or WSL caller reaches a helper on the host or another device; it does
not gain the parent device's desktop by running Reach inside the container.

## 2. Connect from the caller

Install the CLI or locked source checkout on the machine running your agent. A
local caller under the same OS account can use the running helper's saved local
connection. For another device or account, open **Settings → Get pairing code**
on the target and use its copied connection details on the caller:

```sh
reach --device laptop pair https://HOST:7332 --code CODE --fingerprint FINGERPRINT
reach --device laptop call system.info
reach --device laptop call system.capabilities
```

Replace the address, code and fingerprint with the target's values. Use the
reachable LAN or Tailscale address. Pairing saves the link on the **caller**; run
the agent with that same OS account and Reach state directory. Treat the pairing
code and saved credentials as private. See [connection behavior](USAGE.md#connect-and-discover).

The commands use `reach` for readability. Downloads do not necessarily put it on
PATH. Use the full executable path, or prefix commands in a source checkout with
`uv run --frozen`:

| Installation on the caller | CLI executable |
| --- | --- |
| macOS app | `/Applications/Reach.app/Contents/Resources/runner/reach` (adjust if installed under your home Applications folder) |
| Windows extracted archive | `C:\path\to\reach\reach.exe` |
| Linux extracted archive | `/path/to/reach/reach` |
| Source checkout, macOS/Linux | `/path/to/amplifier-smart-tool-reach/.venv/bin/reach` |
| Source checkout, Windows | `C:\path\to\amplifier-smart-tool-reach\.venv\Scripts\reach.exe` |

On macOS, `Contents/MacOS/Reach` launches the app; use the CLI path above for
commands and MCP. Keep the complete downloaded folder or app together.

## 3. Choose the calling interface

### MCP over stdio

Reach's `mcp` command uses **stdio**. The agent host must be able to launch the
executable on the caller. Reach's remote HTTPS listener on port **7332** serves
the device API; it is **not an HTTP MCP endpoint**.

An HTTP-only MCP host needs a supported transport adapter. Reach does not include
one. Confirm that integration before pairing; do not use the device API address
as an MCP URL. A working host CLI alone does not prove a sandboxed or managed
agent can launch it.

In an agent host that accepts stdio `mcpServers` configuration, use an absolute
executable path on the **caller**:

```json
{
  "mcpServers": {
    "reach-laptop": {
      "command": "/absolute/path/to/reach",
      "args": ["--device", "laptop", "mcp"]
    }
  }
}
```

For the same-machine default connection, use `"args": ["mcp"]`. Replace the
command with the actual path from the table. JSON Windows paths need escaped
backslashes, for example `"C:\\Tools\\reach\\reach.exe"`. Hosts with another
configuration format need the equivalent command and argument list. There is no
shell expansion: use a full path rather than `~`, and keep paths with spaces in
one JSON string.

Reach's default state directory is `~/Library/Application Support/Reach` on
macOS, `%LOCALAPPDATA%\Reach` on Windows and
`${XDG_STATE_HOME:-~/.local/state}/reach` on Linux. If you paired using a custom
directory, add `"--state-dir", "/absolute/path/to/state"` **before** `"mcp"` too.
Keep that directory private and persistent; it contains the device credentials.
Each named MCP entry selects one saved device. Configure another entry for
another device.

The adapter exposes four tools:

| Tool | Purpose |
| --- | --- |
| `reach_methods` | List ordinary operations and the selected device's capabilities. |
| `reach_call` | Call one operation with its parameters and optional request ID. |
| `reach_stop` | Stop the selected scope (device by default). |
| `reach_resume` | Deliver a deliberate Resume to that scope. |

`perform` and `decide` are library/CLI capabilities; they are not separate MCP
tools. The dashboard is opened locally by Reach, not embedded as an MCP App.

After the host connects, have **that agent** list Reach's tools, call
`reach_call` with `{"method":"system.info"}`, then call `reach_methods`.
Check that the returned device is the intended one. This verifies the host can
actually call Reach; saving JSON or finding the executable alone does not.
Native screen control may still need the target's OS permissions.

### CLI or Python

Agents with command execution can run `reach --help`, then a capability's help,
and invoke it directly. Use `--device laptop` before the capability when choosing
a saved connection. For scripts and model-backed work, use the locked Python
environment and `Reach(device="laptop")`:

- [Ordinary operations and observed results](USAGE.md#targets-actions-and-results)
- [Natural-language tasks and typed decisions](USAGE.md#models-on-the-caller)

Direct control needs no model. Provider credentials for `perform` and `decide`
belong to the calling process, including the agent host if it launches the CLI.

## Handle the result

Select and retain an explicit browser or window target. Observe the requested
effect; a successful input dispatch alone does not prove the task succeeded.
Human activity yields conflicting work. Wait and observe again before choosing
the next action; ordinary activity does not need a new approval. Keep an explicit
Stop in place until the user deliberately resumes that scope. For an uncertain
action, inspect its receipt and current state before issuing different work.
See [recovery semantics](USAGE.md#yield-stop-and-recovery).

| Symptom | Next step |
| --- | --- |
| Executable not found | Use the installed absolute CLI path and keep the entire distribution together. |
| `not_linked` | Start the helper or pair from the caller's account/state directory. |
| Connection fails | Confirm the helper is running and its copied address is reachable from the caller. |
| A native permission is missing | Open Reach on the target and finish the setup shown there. |
| No tools appear in the agent | Check that host's MCP connection/error log; a skill file alone does not connect MCP. |
| Host accepts only HTTP MCP or rejects local programs | Use a supported transport adapter or host integration. Port 7332 is the device API, not MCP. |
