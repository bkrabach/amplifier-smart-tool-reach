# Qualification

[Reach 0.1.0](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.1.0)
was published November 28, 2026 from clean source
`6159aecb29a7fbcf9a8726fdc7faf98bd59c9330`. The four platform jobs in
[the release CI run](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/46179188758)
passed. Published [qualification receipts](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.1.0/QUALIFICATION.json)
and [archive checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.1.0/SHA256SUMS.txt)
identify the actual artifacts. This page describes that release; later source
changes need separate qualification.

## Installed platforms

| Environment | Observed results |
| --- | --- |
| Ubuntu 24.04, ARM64 | The released executable passed on two hosts: private X11 desktop creation, real terminal typing, correct window PNG, native Chromium keyboard zoom to 200%, Stop rejecting input and surviving helper restart with the desktop, and scoped Resume. Independent browser readback measured a 2× pixel ratio. |
| Ubuntu 24.04, x64 and ARM64 CI | Both packaged executables passed browser form/readback/capture, identity and Stop persistence, and private X11 native typing/capture/200% keyboard zoom. Each platform passed 54 tests and four subtests. This qualifies x64 in the hosted environment, not every physical Linux desktop. |
| Windows, x64 | Ten installed checks passed: dashboard launch, pinned TLS pairing, native/browser capabilities, private Edge, UIA and window capture, WSL access to the outer Windows helper, native application mutation, activity yield and idle retry, persistent Stop/scoped Resume, and real Edge keyboard zoom to 200%. A Linux caller also reached the native Windows helper over pinned TLS. Clipboard mutation was intentionally not exercised. |
| macOS 27.2.1, ARM64 | The final signed, notarized and stapled app passed strict signature and Gatekeeper validation, normal app launch, exact build identity, and four bundled private Edge checks covering DOM input, click/readback and PNG. **Final-app native acceptance remains pending OS Accessibility and Screen Recording grants.** The read-only grant audit still reported both missing; Input Monitoring was granted. |

The Mac's earlier separately signed native helper passed 15 native cases and real
Edge keyboard zoom to 200%, then back to 100%. Those results do not establish
native permission or acceptance for the final outer application. Its qualification
launch suppressed automatic dashboard opening to preserve the pending OS dialog.

Activity tests used independent injected OS events; they do not claim a person
physically exercised every keyboard/mouse combination. Input already delivered
cannot be undone. Cancellation releases held input at supported boundaries.

## Direct tools, decisions and natural-language work

The released Linux ARM64 executable completed the same fresh synthetic Name/Save
form three ways. Independent DOM readback verified `Reach` and `Saved Reach`.

| Method | Time through verified result | Device calls | Model usage |
| --- | ---: | ---: | --- |
| Ordinary script | 0.1256 s | 4 | None |
| Typed choice followed by ordinary script | 4.309 s | 4 | One Agent decision; reported cost $0.004094 |
| Image-enabled Agent task | 12.573 s | 4 within the task, plus independent readback | Reported cost $0.0236381 |

Both model-backed runs used bundled Amplifier Agent with OpenAI `gpt-6.2-sol`.
The typed choice returned `save`; the image-enabled task observed its result
before completion. A separate Anthropic `claude-sonnet-5-5` predicate passed in
2.849 seconds, with reported cost $0.0063899. These are single sequential samples
on already-open, reset pages. Model timings include CLI startup; costs are runtime
estimates, not a general speed or price guarantee.

The bundled MCP executable passed `initialize`, `tools/list` and browser
`tools/call`, including valid PNG image content. A separately installed final wheel
controlled a fresh browser from outside the checkout without importing the model
runtime. All eleven installed capability help entries were checked. Source
installation uses Git and `uv sync --frozen`; general pip/uv-tool dependency
resolution does not apply this project's tested lock and overrides.

## Offline operation and replacement

The released Linux ARM64 executable passed five checks in a fresh container with
networking disabled: launch, verified network isolation, manifest access, a local
browser form with observed result and screenshot, and Stop/Resume. No Reach source,
virtual environment or user state was mounted. An existing browser cache and
Ubuntu libraries/fonts were supplied read-only. This proves operation without a
package index or Python download host once those optional prerequisites are
present; cloud models and remote web pages still require their own connectivity.

A separate five-check replacement fixture used the public Linux ARM64 archive and
synthetic state. Deliberately incomplete extraction failed to launch while the old
installation continued serving. After a complete candidate passed readiness, an
explicit switch preserved device identity, certificate, existing pairing, completed
receipt and sticky Stop in external state. Returning to the retained old folder
also passed. This relocated the **same 0.1.0 build**; it is not evidence of a
cross-version state migration or Windows/Mac replacement. See [Updating](UPDATING.md)
for the manual update and rollback procedure. Owned test processes, containers,
extracted copies and synthetic state were removed; finite receipts were retained.

## Boundaries

- Linux native control is X11. Wayland-native input and AT-SPI trees are unavailable.
  macOS Intel and additional Linux distributions have not received this acceptance.
- The final Mac app still needs its OS grants and native acceptance. Windows needs
  an interactive signed-in desktop; secure/elevated desktops can reject input.
  Unattended unlock and preboot control are outside this version.
- Background Accessibility/UIA actions depend on application support. Native
  keyboard/pointer routes use foreground interaction and yield to activity.
  Browser page events alone cannot reliably attribute browser chrome, native
  dialogs or every overlapping synthetic input.
- Predicate, choice and score decisions use Agent. Specialized decision-service
  connectors are not shipped; other provider/model combinations are not all tested.

Maintained checks live under `tests/common`, `tests/linux`, `tests/macos` and
`tests/windows`. Device addresses, credentials, screenshots and full private
receipts are excluded from the public repository.
