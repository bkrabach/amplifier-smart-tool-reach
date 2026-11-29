# Qualification

[Reach 0.1.2](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.1.2)
was published November 29, 2026 (UTC) from clean source
`abf76f473f870c485683b8fc173f9d7d07d26059`. Its immutable
[qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.1.2/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.1.2/SHA256SUMS.txt)
identify the tested artifacts and any reused evidence. All twelve public assets
were downloaded anonymously and checked. The live download page also passed
desktop, mobile and no-JavaScript checks, including starting all six platform downloads.

## Delivered package checks

All six architecture jobs in the
[release CI run](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/46214034512)
passed. Each used owned windows, profiles or private desktops.

| Packages | Observed results on each architecture |
| --- | --- |
| Linux x64 and ARM64 | Seven bundled-browser and seven native X11 checks, including input/capture, real keyboard zoom to 200%, Stop across restart and scoped Resume. The zoom check closed the browser afterward; it did not assert a return to 100%. |
| Windows x64 and ARM64 | Seven bundled-browser and nine native checks, including pinned TLS pairing, UIA/capture, real Edge keyboard zoom to 200%, activity/idle readback, and Stop across restart. |
| macOS Intel and Apple silicon | Nineteen native, six modal-window and eight bundled Edge checks, including target binding, input release on cancellation, real keyboard zoom to 200% and back to 100%, window closure and persistent Stop. Both DMGs and app ZIPs passed signing, notarization and extraction checks. |

These results qualify the recorded runner environments, not every physical device.
The Linux ARM64 bundle also passed the new Workspace/Settings and authenticated
reopen flow in isolated local state. An installed wheel outside the checkout
passed direct browser/viewer operations, twelve capability-help checks and all
seventeen Smart Tools conformance checks. That wheel was tested at `82f7230` and
is byte-identical to the released wheel; the final source change only made a
timing test deterministic. The receipt preserves both identities.

## Actual Mac update

On a physical Apple-silicon Mac, the signed package passed fourteen setup/reopen
assertions with isolated state and a private Edge browser. After publication, the
normal installation was updated from 0.1.1 to exact 0.1.2. Readback confirmed all
three native permission grants, the existing signing identity, external state,
pairing and Stop records, two authenticated reopens, and the new dashboard.

That update check sent no native input; it does not repeat or relabel earlier
physical native-control tests. Normal Windows and Linux installations were not
updated as part of this release. Earlier provider, MCP and physical-device results
remain attributed to their original versions in the
[0.1.1 receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.1.1/QUALIFICATION.json).

## Standalone-agent acceptance

Additional checks used released 0.1.2 callers, separately from package CI:

| Route | Observed result |
| --- | --- |
| Fresh project → existing macOS 0.1.2 helper | Installed Python library, synthetic Edge form input/click/readback, native keyboard zoom to 200% and back to 100%. CLI discovery passed; a connected MCP agent host was not tested. |
| Raspberry Pi ARM64 host → temporary local helper | Public 0.1.2 CLI identity/capabilities and stdio MCP initialization/tool discovery passed (four tools, 28 operations listed); no desktop input. |
| Linux ARM64 agent → existing Windows x64 0.1.1 helper | Public 0.1.2 CLI controlled a synthetic Edge form; independent readback verified native keyboard zoom to 200% and reset to 100%. Initial focus failures remain recorded. |

The Pi's managed-agent route remains unqualified. Constellation Instance 0.22.17
with Runtime 0.15.16 registers HTTP MCP endpoints, while Reach 0.1.2 provides a
stdio adapter. Its workspace could not launch the host executable, and attaching
that stdio adapter was rejected before creating the requested session. Direct
stdio initialization succeeded; `system.info` returned expected `not_linked`
before pairing. Reach's remote HTTPS device API is not an HTTP MCP endpoint.
No pairing or remote desktop action occurred in that attempt.

Pi-to-laptop and WSL-to-laptop control also remain pending at Windows Security
setup. The optional native Windows local-caller check was not run. Temporary
test links, profiles, callers and credentials were removed; the extracted Pi
client remains for later testing. Existing installations and Stop records were
preserved.

These checks retain source `abf76f473f870c485683b8fc173f9d7d07d26059` for 0.1.2
and `1f43f6c6d2cd8b4aff42aa87de04ed3738ae74db` for the Windows 0.1.1 helper.
They do not qualify a later package or prove managed HTTP MCP integration.

## Open Mac startup warning

Tracked in [issue #5](https://github.com/bkrabach/amplifier-smart-tool-reach/issues/5).

A physical Mac reported an App Management warning while Reach opened installed
Microsoft Edge. Browser form control and native keyboard zoom still passed.
Two proposed launch-flag fixes passed package CI but still produced AppBundles
authorization-denial logs. Those tests did not observe a new visible warning;
the earlier claim that they reproduced it was too strong. Neither candidate was
qualified as a warning fix, and both were withdrawn without a 0.1.3 release.

A later, single startup trace on restored 0.1.2 recorded Edge's denied attempt
to link its installed executable and write a quarantine attribute on a temporary
path. This narrows the investigation; authorization logs alone do not establish
whether a user-visible notification appeared. App Management permissions were
not changed, and the normal installation remains on published 0.1.2.

## Limits and history

Linux native control uses X11; Wayland-native input and AT-SPI trees are unavailable.
Native input requires the appropriate OS grants and an interactive session.
Unattended unlock and preboot control are outside this release. Background actions
depend on application support, and synthetic activity checks do not prove every
physical keyboard/mouse combination. Already delivered input cannot be undone.
See the release receipt and [usage guide](USAGE.md) for route and model limitations.

The [original 0.1.0 qualification](qualification/0.1.0.md) is retained as historical
evidence. Private device addresses, credentials, captures and full operational
receipts are not published.
