# Contributing

Start with [AGENTS.md](AGENTS.md), the [vision](docs/VISION.md), and the relevant
[contract](contracts/README.md). Explain the user-visible problem and the resulting
behavior. Favor a focused change that works end to end.

Amplifier Reach develops and ships independently. You do not need an Amplifier checkout or
installation to contribute. A future product integration should use the public
library, CLI or MCP interface and qualify its own caller-to-Amplifier Reach path.

## Set up and check

```sh
git clone https://github.com/bkrabach/amplifier-smart-tool-reach.git
cd amplifier-smart-tool-reach
uv sync --extra dev --frozen
uv run amplifier-reach --help
uv run pytest
uv run ruff check common platforms tests scripts
node --test tests/extension/browser.test.mjs
```

The browser companion's protocol checks run in Node 20 or newer.

The frozen lock is the supported development dependency set. Start with the
relevant focused checks; the commands above are the broader source checks used
for delivery. Platform skips do not establish support for the skipped behavior.
Read capability help before preparing an optional browser or private desktop.

Common library code lives in `common/`; native adapters and their packaging live
under `platforms/<os>/`. Tests mirror those boundaries. Shared state, transport,
Interruption and model configuration belong in common code.

A change should include meaningful regression checks, updated help when needed,
and relevant installed-platform results. Keep evidence and known limitations
clear. Do not introduce a new service, dependency, configuration system or
abstraction where a small ordinary function solves the problem.

Use owned windows, browser profiles and synthetic state for testing. For a caller
interface change, exercise a real call through that interface and inspect the
effect. For packaging changes, check the installed artifact outside the source
checkout. Keep private state, credentials and user captures out of contributions.

For documentation-only changes, read the complete changed passages, check local
links and walk through the affected documented scenario. Do not install services
or run models merely to check prose, or claim that a documentation check proves
live behavior.

## Prepare the contribution

For a change to a shared promise, update its contract and explain why the change
is desirable. Keep implementation decisions within those promises independent.
The working method in [AGENTS.md](AGENTS.md) applies Converge without a separate
sign-off for ordinary implementation choices.

Describe the problem, resulting behavior, checks actually run and relevant limits
in the pull request. Link supporting evidence instead of copying a long activity
log. A missing check remains unverified; an earlier result keeps its original
version. Follow the [code of conduct](CODE_OF_CONDUCT.md), and use
[SECURITY.md](SECURITY.md) for vulnerabilities rather than a public issue.

Releases publish from this repository; see
[delivery](contracts/verification-and-delivery.md). Report source checks, package
qualification, publication and live adoption separately. Clean obsolete owned
test resources while retaining useful evidence and intentionally kept sessions.
