# Native macOS backend

Download the disk image for **Apple silicon** or **Intel**, open it, and drag
**Amplifier Reach** to **Applications**. Open Amplifier Reach from Applications. The app and disk
image are signed and notarized; a ZIP is also provided for managed installs.
Both distributions use the same app identity and external settings directory.
Keep the previous app until the replacement opens successfully.
In the menu bar Amplifier Reach shows its mark, an R cut out of a filled square,
and no text. While an agent has work on this Mac a dot sits on the square's top
right corner; the tooltip says which state it is.
Use **Open Amplifier Reach** in that menu to return to the dashboard. It reuses this
installation's local connection and prefers Edge, without another pairing code
or helper. The same action is available as `amplifier-reach open`.

`amplifier_reach_macos.MacOSBackend` uses a small Swift helper and Apple frameworks. It needs
no model or PyObjC runtime.
The helper runs in the logged-in Mac session, even when its caller connects by SSH.

The backend discovers windows, exposes Accessibility observations/actions, captures
one selected window, and sends native keyboard, text, pointer, scroll and drag
input. Text uses Unicode key events and does not modify the clipboard. Explicit
clipboard reads/writes are also available. Native input uses short foreground
bursts; Accessibility operations can work in the background. It does not claim
that all native keyboard input is background-safe.

Targets bind a window number, PID and process start time. The Accessibility window
for a target is the one with that same window number, so windows sharing exact
bounds (maximized, tiled) or titled differently by Accessibility still bind to
themselves. Reading that number uses `_AXUIElementGetWindow`, which Apple does not
publish. The helper looks it up at run time; when it is missing or fails, the helper
falls back to matching bounds, then an identical title, and refuses an ambiguous
match. Native dispatch verifies
the selected window's focus; pointer coordinates are **window-local logical
points**. Screenshots contain pixel dimensions, scale and global logical origin.
Modal panels and attached sheets are separate targets. When a sheet takes focus,
input aimed at its parent stops; observe and select the sheet before continuing.
Accessibility references expire when that window is observed again. A native
event's `dispatched` result is not proof of the app's final effect: observe it.

The helper watches physical input, ignores its tagged events, and releases held
input when cancelled. `set_cancel_event()` and `release_inputs()` connect a host's
Stop to an in-flight action. The common Amplifier Reach controller owns interruption and
automatic idle continuation. `activity()` reports app idle plus desktop idle;
native foreground operations need the latter. The helper independently yields
when the desktop was active within the last second or physical input is still
held. Its event tap tracks key and button release separately from its own input,
so a quiet held modifier/button cannot look idle. If input monitoring is
unavailable it reports a foreground idle fallback instead of claiming exact
human/synthetic attribution.

Accessibility and Screen Recording permission are required for their respective
features. Input Monitoring enables direct activity attribution. `capabilities()`
reports the actual grants. A new signed app identity can require native setup even
when another application already has access.
Opening Amplifier Reach.app starts setup automatically: Amplifier Reach opens the next missing macOS
permission panel, waits for the person to authorize access, then advances to the
next permission. It does not repeatedly reopen a pending panel. The dashboard
refreshes permission status automatically; **Set up Mac access** and the menu-bar
item remain available to retry setup. `request_permissions(kind="all")` exposes
the same model-free, one-panel-at-a-time operation. Amplifier Reach never changes macOS
privacy databases or confirms an OS authorization for the person. If macOS
requests a restart, quit and reopen Amplifier Reach. The stable app identity retains
existing grants across signed updates. On macOS 27.3 and later, Accessibility may
appear as **System & App Protection Override** in Privacy & Security; if Amplifier
Reach is not listed automatically, add it with `+` (use ⇧⌘G in the file picker to
reach a hidden folder).
Screen capture setup uses Apple's ScreenCaptureKit permission request with a
declared purpose in both app bundles, without taking a screenshot. If macOS
declines the request, Amplifier Reach opens the Screen Recording settings pane; only the
person authorizes access. Amplifier Reach retries its activity monitor after a grant and
does not request another Input Monitoring grant when Accessibility already lets
that monitor work.

The package includes helper source. Development use compiles it locally with
Apple command-line tools. Set `AMPLIFIER_REACH_MACOS_HELPER` to an already built executable
to avoid compiling. A signed companion is built on a Mac with:

```sh
python -m amplifier_reach_macos.build_helper --output ./dist --universal --identity "$AMPLIFIER_REACH_SIGNING_IDENTITY" --notary-profile "$AMPLIFIER_REACH_NOTARY_PROFILE"
```

Those values select existing local Keychain entries; the command does not export
or import signing credentials. The helper app has its own Amplifier Reach bundle identity.
The first supported source target is macOS 13+, with actual installed results
recorded separately; building for an OS does not by itself qualify every version.

`tests/macos/NativeFixture.swift` and `installed_smoke.py` exercise two dedicated
native windows. They never use the person's documents as a test target. Platform
test receipts belong outside the public source tree.
