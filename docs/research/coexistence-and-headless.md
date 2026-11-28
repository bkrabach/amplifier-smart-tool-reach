# Coexistence, headless Linux, and early distribution

Research dated November 28, 2026. These are findings and proposals for the Reach
vision/contracts discussion. They are not accepted contracts or implemented
capabilities. The name and public repository are selected; implementation follows
review and agreement on the vision and contracts. Brian subsequently approved
Reach creating its own private Linux desktop when needed and requested the
[draft vision](../VISION.md) and [contracts](../../contracts/README.md). That scope
decision is reflected below; the detailed implementation remains unqualified.

**Design direction: continue useful background work whenever it does not conflict
with the person.** A device-wide pause on every human input would unnecessarily
stop independent browser tabs, background app operations, and separate desktops.
The unit of coordination should follow the action's actual effects.

## What the existing experiences establish

| Experience | Documented behavior | Implication for Reach |
| --- | --- | --- |
| OpenAI desktop Computer Use | Supports background app work on macOS. Its Windows desktop control uses the active foreground session; the guidance suggests a VM when independent work is needed. | Prefer background capability, and recognize actual foreground requirements per platform/action. |
| OpenAI browser experiences | Existing-profile extension and separate built-in/cloud browsers provide different working contexts. | Keep account/profile choice explicit. Browser operations need not inherit desktop-wide input constraints. |
| Claude Desktop | On macOS 15+, background windows are the default, pointer/keyboard takeover is avoided, and it generally waits while the person types. Full-screen fallback has separate session approval in that product. | Background interaction should lead. Reach can apply the task's existing authority while handling temporary input conflict internally. |
| Claude Code CLI | Its macOS computer-use integration holds a machine-wide lock for the session, including between turns. | This is a particular product coordination choice, not evidence that Reach needs a session-long machine lock. |
| Browser Use native harnesses | macOS has app-specific activity detection and fresh-state requirements after yielding. Windows supports native control with app-dependent background delivery. | Borrow the mechanisms selectively and qualify exact app/window behavior. |

Sources: [OpenAI Computer Use](https://learn.chatgpt.com/docs/computer-use),
[OpenAI browser](https://learn.chatgpt.com/docs/browser),
[OpenAI browser extension](https://learn.chatgpt.com/docs/chrome-extension),
[Claude Desktop computer use](https://support.claude.com/en/articles/14128542-let-claude-use-your-computer-in-cowork),
[Claude Code computer use](https://code.claude.com/docs/en/computer-use).

The public documentation does not expose all native implementation details,
precise idle thresholds, or durable Stop semantics. The product observations
above do not establish that another package can reuse those private drivers.

## Lessons from the existing source

Amplifier Browser Bridge's DOM/browser protocol operations and UI-use's separate
browser sessions already demonstrate work that does not need the OS pointer.
The older computer-use controller's Edge fixture contributed useful target
identity, held-key cleanup, idle retry, and explicit Stop handling. Its narrow
fixture and chat-specific authorization plumbing should not define Reach's
general API.

[macos-harness](https://github.com/browser-use/macos-harness/tree/43d9edf8286153482348b15f7d8c22d9e38f6c6b)
prefers accessibility operations and targets events to apps. It identifies its
own synthetic events, yields after human interaction with the app, waits for
quiet, and requires a new observation. Its keyboard path follows the app's current
key window, which needs extra care for exact window targeting. Some background
mechanics use undocumented OS behavior. Caller interruption is not a durable
device Stop.

[windows-harness](https://github.com/browser-use/windows-harness/tree/46a37cf1d411c7816adffc274d5bdc2cca2bd9f0)
shows native Windows control without WSL and explicit reporting of unsupported
background operations. Its foreground-first behavior and use of the global
clipboard should not become universal Reach defaults.

Historical Amplifier sources:
[Browser Bridge](https://github.com/microsoft/amplifier-browser-bridge/tree/f08020c8768f350f281fb880b3755cff6b756a40),
[UI-use](https://github.com/microsoft/amplifier-bundle-ui-use/tree/5e3b08b8e06a6095314200476d387508ddb32f67),
[computer-use controller](https://github.com/microsoft/amplifier-bundle-computer-use/tree/89333b0dd569345cc2f232576ed4dce95e827f97).
These remain references, not proposed runtime dependencies.

## Proposed coexistence behavior

1. Prefer browser protocol, native accessibility, or another suitable structured
   action that preserves the person's focus, pointer, keyboard, and clipboard.
2. Let independent targets continue concurrently. Typing in one app should not
   suspend an unrelated browser task or a private remote desktop.
3. When the person interacts with the same target, yield conflicting actions on
   that target. Keep harmless independent work available. A backend that can only
   distinguish apps may need to yield at app scope.
4. When an action truly needs the shared foreground/pointer/keyboard, wait for
   idle automatically, perform a short group of actions, and release that use
   promptly. New human input yields immediately at the next cancellable boundary
   and releases held keys/buttons.
5. Re-observe after idle or interruption before continuing. Do not repeat an
   action merely because its response was lost.
6. Explicit Stop remains stopped through idle, reconnect, and worker restart
   until deliberate Resume. Ordinary activity is a temporary yield, never a new
   permission requirement. Apply Stop to the task or device the person selected.

The companion should coordinate only genuinely conflicting inputs. Scripts and
batches use the same path so they do not accidentally defeat coexistence. A
background operation can still affect global focus or clipboard state; those
effects need testing rather than inference from the API's name. Prefer direct
text insertion, and never restore an old clipboard over a newer user copy.

## Headless Linux is useful in two forms

| Mode | User-facing meaning | Suitable work |
| --- | --- | --- |
| Headless browser | A browser runs without a visible desktop window. Pages still render and can produce screenshots. | Web tasks, extraction, forms, browser automation. |
| Private virtual desktop | Native apps have windows on a virtual screen with separate focus and input. No physical monitor is required. | Desktop apps, native dialogs, browser chrome, real keyboard interactions. |

Modern Chrome shares its headless and normal browser implementation. A browser
running inside a virtual display is a separate deployment choice.
[Chrome headless documentation](https://developer.chrome.com/docs/automation-and-testing/headless).

Xvnc supplies a virtual X display and a remote viewer connection. It is a useful
first candidate with a lightweight window manager. Xvfb plus a viewer, and
qualified Wayland/RDP sessions, are alternatives to evaluate. A virtual display
separates UI and input; a container or VM provides additional process/filesystem
separation when needed.
[Xvnc documentation](https://tigervnc.org/doc/Xvnc.html),
[GNOME remote-desktop modes](https://github.com/GNOME/gnome-remote-desktop/blob/main/docs/configuration.md).

Opening a viewer should show the existing session without stopping it. Human
input through that viewer should yield control; explicit Stop should persist.
Activity on the caller's unrelated physical desktop should not pause the virtual
session. A headless-browser viewport stream is not a native browser window, and
we should not promise seamless conversion to a visible browser with all live
state preserved.

**Scope approved by Brian on November 28, 2026:** Reach can prepare its own
private Linux desktop when needed, including on a standalone headless machine. DTU and
Reality Check remain optional providers of larger test environments and can pass
Reach an existing target. Reach need not become a general VM/container manager.
Headless browser-only use should not install a desktop stack.

## Early distribution

Use the existing macOS Developer ID signing and notarization route for Reach,
with its own stable app identity. Signing is reusable infrastructure; native
capture/input grants still need a working setup flow for the new app.
[Apple Developer ID guidance](https://developer.apple.com/help/account/certificates/create-developer-id-certificates/).
The existing Amplifier macOS client provides public examples of
[inside-out signing](https://github.com/microsoft/amplifier-client-macos/blob/e6e286c68bf0d5d3377524765e2269875d854e85/sign-app.sh)
and [notarization with an existing keychain profile](https://github.com/microsoft/amplifier-client-macos/blob/e6e286c68bf0d5d3377524765e2269875d854e85/notarize-app.sh).
Current certificate/profile availability will be checked when building the first
Reach artifact; no signing operation was performed for this research.

For Windows, a native portable download is a reasonable first pass. Existing
signing can be used where available; obtaining new certification or store
enrollment should not delay early builds. Ordinary SmartScreen warnings may
allow the user to continue, but Smart App Control or managed policy can block
unsigned applications entirely. Report the actual condition rather than promise
every warning is dismissible.
[Microsoft distribution guidance](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation).

Keep the initial helpers in user space and use established OS interfaces. A
custom kernel driver and its separate signing requirements are unnecessary for
the proposed first-pass browser and desktop operations.

For Linux, start with a versioned archive and an optional prepared image, bundling
the user-space runtime where practical. Record supported distributions and real
system dependencies. No GUI, certificate enrollment, or app store should be
required for ordinary headless use.

These proposals still require installed-platform experiments: focus preservation,
same-target human activity, native input, clipboard conflicts, idle continuation,
Stop across reconnect, viewer takeover, and clean-device setup. No live platform
qualification was performed for this research note.
