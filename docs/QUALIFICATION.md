# Qualification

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
