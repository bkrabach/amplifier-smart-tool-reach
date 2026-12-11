# Native Windows adapter

`amplifier_reach_windows.WindowsBackend` runs in native Windows Python in the signed-in
interactive session. WSL is not required. A WSL or remote caller connects to the
companion in that Windows session; it must not assume its own SSH/service session
has an interactive desktop.

Capabilities report `ready: true` only while the companion's window station is
`WinSta0` and it can open the `Default` input desktop. They report `ready: false`,
with the observed `session`, when the workstation is locked, a UAC prompt or screen
saver owns input, or the process runs as a service. Caller readiness with
`require_native` follows that claim.

The adapter uses Win32 through `ctypes` for window discovery, physical-pixel window
captures, keyboard/mouse input and clipboard text. Native input binds the window
handle to its process identity. It activates that window when needed and checks
the binding/foreground before each event. Occluded pointer positions and disabled
windows with a modal dialog fail explicitly; input never falls through to whichever
window happens to have focus.

`edge_setup.py` holds how Edge's Extensions page and the folder picker are
recognised, for the shared flow that puts the companion into an Edge profile
(`browser.extension.load`). It reads observation nodes only, so it also loads on
other systems for tests.

Windows UI Automation provides bounded observations and semantic actions. A small
`.NET` helper uses the system accessibility assemblies directly. It is independent
of PowerShell execution policy. To prebuild it on Windows before packaging:

```console
python -m amplifier_reach_windows.build_helpers
```

Bundle the resulting `amplifier_reach_windows/uia.exe` alongside the package. Source installs
can build a source-hashed cached helper with Windows' installed .NET compiler;
when that compiler is absent they need the prebuilt artifact. No third-party
Python library or model is required by this adapter itself.

Native keyboard/mouse actions require shared foreground input. `ui.set_value`
with `background: true` sets an exact UIA ValuePattern element with UIA2 automatic
focus disabled; controls without this pattern report unsupported. Other UIA
actions report desktop scope because Windows may automatically focus them or open
windows. The target application's own behavior can still change focus.
`activity()` reports desktop idle and `target_idle_seconds` from native
hooks; the engine chooses the relevant scope. Events marked by Amplifier Reach are excluded
from its own activity clock. External injected events count as activity too.
Held external keys and mouse buttons keep the relevant input scope busy even
when no new events arrive; native input waits until they are released.
If Windows declines programmatic activation, Amplifier Reach can select a visible caption
verified by native hit testing on that exact window, then verify foreground again.
When another window covers the caption, as a maximized window a person used last
does, the selected window is held always-on-top for that one click and released
straight after. If it is still covered, it goes back beneath the window it was under.
It never types an activation key into an unrelated application.
When another window still keeps the foreground, the refusal names that window's app
and class. A Windows Security prompt or a UAC prompt causes this until a person
answers it. A firewall prompt (`PickerHost.exe`) dims its whole display, and windows
on other displays still come forward. A credential prompt (`CredentialUIBroker.exe`)
stops all sent input while it is in front. An always-on-top window over the title
bar causes it too. UI Automation, browser control and capture continue in every case.

`set_cancel_event()` makes native sequences and UIA helper waits cancellable.
`release_inputs()` releases Amplifier Reach's held keys/buttons. Interruption,
automatic waiting and retry after re-observation are common-engine behavior.
Calling the raw adapter does not itself create an interruption epoch.

Window capture uses PrintWindow and includes physical bounds, pixel dimensions
and origin. Some applications do not render through that API; a successful bitmap
return is not proof of meaningful application content. Secure/elevated desktops
may reject native input. These limits are reported rather than replaced with an
unrelated full-desktop input or screenshot.

Native acceptance is in `tests/windows/native_smoke.py`. It launches dedicated
WinForms and Guest Edge fixtures, checks actual UI effects and real keyboard zoom,
then closes only its own windows/processes. Its evidence belongs outside the
public repository. Ordinary portable unit tests do not launch desktop fixtures.

### Optional Tailscale access

Amplifier Reach's remote helper listens with its own TLS on port 7332. The first
`--remote` start from a new program path, or on a network profile without a rule
for it, makes Windows show its firewall prompt. That prompt holds the foreground
until a person answers it, so native input is refused until then; installing an
update into a new folder asks again. If Windows inbound
networking does not admit that connection, an existing Tailscale installation can
forward a tailnet port to the loopback helper without changing Windows firewall
policy. Inspect the current configuration first:

```console
tailscale serve status --json
tailscale serve --bg --yes --tcp=7332 tcp://127.0.0.1:7332
```

Add this only when port 7332 is unused. Preserve every existing Serve mapping;
do not reset Serve, replace its configuration, or override an existing web UI.
Use the resulting device name or Tailscale address with Amplifier Reach's normal pairing
code and certificate fingerprint. Amplifier Reach still terminates and verifies its own
TLS connection. This exposes the helper within the tailnet, not on the public
internet. The route does not start Amplifier Reach itself.
For this Tailscale route, decline the Windows public/private network access prompt
if it appears; the loopback forwarder already provides the connection. Direct LAN
access still needs the host's ordinary inbound network setup.

Remove only this mapping when retiring this helper:

```console
tailscale serve --tcp=7332 off
```

`tests/windows/binary_smoke.py` exercises the downloadable executable, its visible
dashboard, TLS pairing, native UIA/PNG, activity retry, and stale-work rejection across restart.
Its optional WSL check calls the outer Windows helper over the configured route;
WSL is a caller in that test, never a dependency of the Windows adapter.
