# Contributing

Start with [AGENTS.md](AGENTS.md), the [vision](docs/VISION.md), and the relevant
[contract](contracts/README.md). Explain the user-visible problem and the resulting
behavior. Favor a focused change that works end to end.

```sh
git clone https://github.com/bkrabach/amplifier-smart-tool-reach.git
cd amplifier-smart-tool-reach
uv sync --extra dev --frozen
uv run pytest
uv run reach --help
```

Common library code lives in `common/`; native adapters and their packaging live
under `platforms/<os>/`. Tests mirror those boundaries. Shared state, transport,
Stop/Resume and model configuration belong in common code.

A change should include meaningful regression checks, updated help when needed,
and relevant installed-platform results. Keep evidence and known limitations
clear. Do not introduce a new service, dependency, configuration system or
abstraction where a small ordinary function solves the problem.

For a change to a shared promise, update its contract and explain why the change
is desirable. Keep implementation decisions within those promises independent.
Releases publish from this repository; see [delivery](contracts/verification-and-delivery.md).
