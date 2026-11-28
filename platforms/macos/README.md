# Native macOS backend

`reach_macos.MacOSBackend` uses a small Swift helper and Apple frameworks. It needs
no model or PyObjC runtime.
The helper runs in the logged-in Mac session, even when its caller connects by SSH.

The backend discovers windows, exposes Accessibility observations/actions, captures
one selected window, and sends native keyboard, text, pointer, scroll and drag
input. Text uses Unicode key events and does not modify the clipboard. Explicit
clipboard reads/writes are also available. Native input uses short foreground
bursts; Accessibility operations can work in the background. It does not claim
that all native keyboard input is background-safe.

Targets bind a window number, PID and process start time. Native dispatch verifies
the selected window's focus; pointer coordinates are **window-local logical
points**. Screenshots contain pixel dimensions, scale and global logical origin.
Accessibility references expire when that window is observed again. A native
event's `dispatched` result is not proof of the app's final effect: observe it.

The helper watches physical input, ignores its tagged events, and releases held
input when cancelled. `set_cancel_event()` and `release_inputs()` connect a host's
Stop to an in-flight action. The common Reach controller owns durable Stop and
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
The dashboard's **Set up Mac access** button and Reach's menu-bar item open the
next missing native permission panel. `request_permissions(kind="all")` exposes
the same model-free setup operation; it never changes macOS privacy databases.
Grant Reach access in that panel, then refresh the dashboard. If macOS requests
a restart, quit and reopen Reach. The stable app identity retains existing grants
across signed updates.

The package includes helper source. Development use compiles it locally with
Apple command-line tools. Set `REACH_MACOS_HELPER` to an already built executable
to avoid compiling. A signed companion is built on a Mac with:

```sh
python -m reach_macos.build_helper --output ./dist --universal --identity "$REACH_SIGNING_IDENTITY" --notary-profile "$REACH_NOTARY_PROFILE"
```

Those values select existing local Keychain entries; the command does not export
or import signing credentials. The helper app has its own Reach bundle identity.
The first supported source target is macOS 13+, with actual installed results
recorded separately; building for an OS does not by itself qualify every version.

`tests/macos/NativeFixture.swift` and `installed_smoke.py` exercise two dedicated
native windows. They never use the person's documents as a test target. Platform
test receipts belong outside the public source tree.
