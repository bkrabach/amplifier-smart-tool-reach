# Qualification

## Release 0.3.0

[Amplifier Reach 0.3.0](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.3.0)
was published from `08b6507835b3e56c5d1f237ce3e2b025f468ef61`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.3.0/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.3.0/SHA256SUMS.txt)
record the final artifacts, original test identities and scoped evidence reuse.

- All six native CI builds passed on the
  [final source](https://github.com/bkrabach/amplifier-smart-tool-reach/actions/runs/46347078380):
  Linux, Windows and macOS on x64 and ARM64. Both Mac architectures passed signed
  and notarized app/DMG checks, ZIP extraction and package identity checks.
- Fresh wheel and source-package checks covered rebuilding from the source
  archive, installed help and identity, quiet helper start/reuse, scoped setup,
  browser input/readback, and SDK MCP discovery and Unicode input. The wheel ran
  on Linux ARM64 with the locked dependencies; this does not establish wheel
  execution on every OS or unconstrained dependency resolution.
- Actual Unified AppService connections used SDK MCP and packaged helpers on
  macOS, Windows and Linux. The final Apple silicon package passed foreground
  discovery, scoped images, native Unicode typing and independently observed
  keyboard zoom to 200% and back to 100%. It also passed activity yield and
  independently reachable interruption, stale-work rejection and fresh work
  without Resume. These tests used synthetic conversations and owned windows;
  they did not invoke a paid model through Unified.
- Final Windows and Linux packages passed separate identity, MCP discovery,
  Unicode input/readback and image checks. Their native behavior evidence below
  retains its earlier source identity. The Windows and Mac activity checks used
  reported viewer events; the Linux check used its private X11 desktop. These
  are not new physical-human hardware trials.

Reused checks are limited to the unchanged source recorded in the receipt:

| Evidence | Original source | Scope and limits |
| --- | --- | --- |
| Windows and Linux native control through Unified | `79737a6` | Exact foreground, scoped images, native input, activity yield, interruption and fresh work. Final package and MCP readback checks are separate. |
| Real image-only model task and interruption | `448a4ad` | OpenAI `gpt-6.2-sol` through the installed caller's SDK MCP path; an admitted task was interrupted, then a fresh task completed with independent readback. Unchanged intelligence and control code is mapped explicitly; final method discovery and UTF-8 decoding were tested anew. This is not a model task through Unified. |
| Existing-profile Edge companion | `5f96681` | Actual native messaging, DOM/CDP use, retained state, reload and archives. Companion/browser/archive code is unchanged apart from the manifest version; new registration ownership checks and a new physical setup run are outside this reused evidence. |

The Mac test exercised the isolated public runner and signed native helper while
preserving the normal installation. It did not launch the outer app's quiet-start
route or establish physical Intel Mac acceptance. Unified's own product release
is separate from these observed host integration checks.

After publication, all 13 assets were downloaded anonymously and matched the
staged hashes and checksum manifest. The downloaded Linux ARM64 package passed
ten runtime checks covering CLI/HTTP MCP discovery, authenticated identity,
browser input/readback and screenshots, restart, and fresh work after interruption.
Its browser and OS prerequisites were already installed. This check did not
execute the other downloaded platform binaries or establish an external managed
host connection; the Unified checks above provide their own host evidence.

## Release 0.2.0

[Amplifier Reach 0.2.0](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/tag/v0.2.0)
was published from `9868df1a02f23fae396696d24cf46b5bfb251028`.
Its [qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.2.0/QUALIFICATION.json)
and [checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.2.0/SHA256SUMS.txt)
bind the evidence to the exact downloads.

- All six native CI builds passed: Linux, Windows and macOS on x64 and ARM64.
  macOS DMGs and ZIPs are signed and notarized.
- Physical-device checks covered macOS Edge profiles and keyboard zoom,
  Pi-to-Windows control through a managed agent's authenticated HTTP MCP
  connection, and Linux browser/private-desktop control. The receipt identifies
  which checks ran on the final package and which reuse unchanged source.
- Fresh wheel and source-package installs passed. A real model-backed task entered
  and submitted a visual value, then independently confirmed the result.

After publication, all 13 assets were downloaded anonymously and matched the
prepared hashes. The downloaded Linux ARM64 binary passed nine runtime checks,
including browser input/readback, screenshots, authenticated HTTP MCP, identity
after restart, and fresh work after interruption without Resume. This public
download check does not claim execution of every downloaded platform binary.

## Choose a release

Use the [latest published release](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/latest)
for downloads and release notes. Each release carries its own **QUALIFICATION.json**
and **SHA256SUMS.txt**, recording source revisions, artifact hashes, checks and limits.
Open a specific versioned release to keep those references fixed; `latest` follows
new releases.

- [Latest qualification receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/latest/download/QUALIFICATION.json)
- [Latest archive checksums](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/latest/download/SHA256SUMS.txt)
- [All published versions](https://github.com/bkrabach/amplifier-smart-tool-reach/releases)

## Read the evidence in scope

Match the receipt's source and artifact hash to the package you use. Source tests,
installed-package checks, native CI and physical-device acceptance describe
different environments. Discovery or a successful tool call alone does not prove
that desktop input reached its intended target. Reused evidence retains its
original identity and states what remained unchanged.

Qualification records conditions, observed outcomes and untested routes. OS grants,
interactive-session requirements, browser support and calling-host compatibility
still apply; see [usage](USAGE.md) and [agent setup](AGENT_SETUP.md). A release receipt
is fixed when published. Later device checks or investigations do not retroactively
change what it tested.

## History

- [0.1.2 qualification and follow-up acceptance](qualification/0.1.2.md), including
  limitations and investigations recorded at that time.
- [0.1.1 immutable release receipt](https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/v0.1.1/QUALIFICATION.json).
- [0.1.0 qualification](qualification/0.1.0.md).

Historical limitations describe those versions and test conditions. Current release
evidence belongs to the selected release above. Private credentials, device
addresses, captures and full operational logs remain outside this repository.
