# Qualification

Development-build evidence, recorded November 28, 2026. These checks qualify the
listed behavior on the tested builds. Final release artifacts still need their
own build identities and acceptance receipts; publication is tracked separately.

## Native platforms

| Environment | Observed results |
| --- | --- |
| Ubuntu 24.04, ARM64, two hosts | A fully bundled executable created private X11 desktops, typed into a real terminal, captured the correct offset window, and used native keyboard shortcuts to zoom Chromium to 200%. The browser showed its 200% indicator and independent DOM readback measured a 2× pixel ratio. A retained desktop and explicit Stop survived helper restart; scoped Resume restored control. Both helpers and test desktops were closed afterward. |
| Windows, x64, installed package | Sixteen native checks passed: window discovery, UI Automation reads/writes/button invocation, Unicode typing, pointer input, scroll, drag release, cancellation, target identity, and native Edge keyboard zoom to 200%. A background UIA value write preserved the foreground Edge window. The clipboard mutation check was skipped to preserve existing rich clipboard content. |
| Windows, bundled executable | The no-argument application opened its dashboard, authenticated TLS pairing worked, bundled UIA/capture and native application mutation worked, and Stop survived helper restart. A WSL caller and a Linux caller reached the native Windows helper over an existing Tailscale route. |
| macOS 27.2.1, ARM64, signed native helper | Fifteen checks passed using two dedicated windows: exact-window Accessibility operations, native keyboard/Unicode/pointer input, drag/scroll, screenshot scaling, stale target rejection, interrupted drag release and temporary activity yield. Real native keyboard shortcuts zoomed a dedicated Edge window to 200%, then restored 100%. Final application packaging/launch acceptance is separate from these helper results. |

Linux has twelve real-X11 regression cases, including held-input handling, independent
private displays, retained session reconnect, stale session rejection, and window-manager startup readiness/failure cleanup. The
packaged Linux workflow ran on both hosts with executable SHA-256
`f1ebb43986bcab3fb72a57b576c0ea34d30bbe66faf9a236c68f4098411446e6`.
This is the tested development executable, not a promise about a later download.

The activity tests exercise actual OS event delivery with an independent injected
source. Linux uses a non-XTEST Xvfb source, macOS uses untagged native events, and
Windows uses an independent input source. They verify cancellation and attribution
without claiming a person physically operated every keyboard/mouse combination.
Already-delivered input cannot be undone; cancellation happens at a supported
boundary, with held input released.

## Connections and agent hosts

A Docker container paired with a host helper over pinned TLS, performed ordinary
file/process operations, reconnected after helper restart, observed persistent
Stop, resumed deliberately and verified revocation. The owned containers were
removed after the test. WSL-to-Windows and Linux-to-Windows remote calls also ran
against the actual native helper.

The bundled MCP executable passed a real stdio exchange: `initialize`,
`tools/list`, and `tools/call` of a browser observation. The response included a
valid PNG as MCP image content. This establishes that the packaged tools can be
listed and called; each agent host still needs its own MCP configuration.

## Direct tools, decisions and natural-language work

The same bundled Linux executable completed an identical synthetic form in three
ways. Each started with a fresh page containing a Name field and Save button.
Independent DOM readback verified the field held `Reach` and the page displayed
`Saved Reach`.

| Method | Time through verified result | Device calls | Model usage |
| --- | ---: | ---: | --- |
| Ordinary script | 0.203 s | 4 | No model calls |
| Typed choice through Agent, followed by ordinary script | 4.494 s | 4 | One decision run, two provider requests; reported cost $0.004010 |
| Image-enabled Agent task | 12.050 s | 4 within the task, plus independent readback | One task run, six provider requests; reported cost $0.0233622 |

Both model-backed runs used the actual bundled Amplifier Agent runtime with
OpenAI `gpt-6.2-sol`, low reasoning effort. The decision returned the allowed
choice `save`. The Agent task had screenshots enabled and observed the final
result before declaring completion. Runtime usage reported 1,690 input / 63
output tokens for the choice and 16,360 input / 159 output tokens for the task;
the latter included 11,662 cache-read and 4,484 cache-write tokens.

These are single sequential samples on already-open, reset pages. Model timings
include CLI startup; costs are the runtime's reported estimates. Browser launch,
network conditions, provider caching and task complexity can change the results.
The bundled executable also answered an Anthropic `claude-sonnet-5-5` predicate
in 2.676 seconds. A clean Docker run, with no source checkout or host caches
mounted, answered an OpenAI predicate in 3.572 seconds using the bundled runtime.
Other provider/model combinations have not all received live acceptance.

## Git and library installation

The supported source installation uses Git and `uv sync --frozen`; downloaded
executables carry their dependencies. The project lock preserves the tested
Agent and tool-module source revisions. General `pip install` or `uv tool install`
resolution does not apply the project's lock/overrides and is not an advertised
installation route for this version.

Wheel and source archives were built and inspected. The wheel carries the one
canonical manifest and its runtime resources; the source archive carries the
descriptor and `uv.lock`. A wheel installed into a separate locked environment
was exercised from outside the checkout, with imports resolving to installed
`site-packages`. The installed library controlled a fresh browser through its
helper and independently verified the changed page title without model credentials.
All seventeen Smart Tools conformance rules passed against the extracted source
distribution using the installed CLI, with zero skipped rules. Every capability's
installed help was also compared with the library's help accessor.

## Current boundaries

- Native Linux control is X11. Wayland-native input and Linux AT-SPI trees are
  explicitly unavailable. Browser protocol and private X11 desktops remain usable.
- macOS needs the OS capture/input grants. Windows needs an interactive signed-in
  desktop; elevated or secure desktops can reject input. Unattended unlock and
  preboot control are outside this version.
- Background Accessibility/UIA operations depend on application support. Native
  keyboard/pointer routes use the foreground interaction path and yield to activity.
- Browser page events provide limited activity attribution. Browser chrome,
  native dialogs and overlapping synthetic input need the native route or its
  broader sensor. No perfect physical-user attribution is claimed.
- Typed predicate, choice and score decisions currently use Agent. Specialized
  decision-service connectors are not shipped. Direct operations require no model.
- Linux x64, macOS Intel, additional Linux distributions and additional browser or
  provider versions require their own native/package acceptance before being
  described as tested.

The maintained checks live under `tests/common`, `tests/linux`, `tests/macos` and
`tests/windows`. `tests/linux/package_smoke.py` exercises a downloaded executable
through the helper API using only a standard-library test driver. Screenshots,
device addresses, local credentials and full private receipts are intentionally
kept out of the public repository.
