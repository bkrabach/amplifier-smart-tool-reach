# Amplifier Reach

**Browser and computer control for people, agents and scripts.** Use this device,
another device, or a private Linux desktop through one standalone Smart Tool.

[Website](https://bkrabach.github.io/amplifier-smart-tool-reach/) ·
[Downloads](https://github.com/bkrabach/amplifier-smart-tool-reach/releases) ·
[Agent setup](docs/AGENT_SETUP.md) · [Vision](docs/VISION.md) · [Contracts](contracts/README.md)

Amplifier Reach provides ordinary library, CLI and MCP operations for capable
agents and scripts. Its optional intelligence uses Amplifier Agent to carry out
natural-language tasks and fast typed decisions over those same operations.
Direct control needs no model or AI account.

- Work in existing signed-in Edge profiles or separate browsers. Inventory tabs,
  capture live state and investigate network, console and performance issues
  without silently refreshing valuable pages.
- Control native apps on Windows, macOS and Ubuntu/Linux. Connect over local
  access, LAN, Tailscale or an existing route; callers may run in WSL/containers.
- Use a headless browser or create a private Linux desktop when no monitor is
  attached. Prefer background operations so people can keep working.
- Choose browser-only or full computer access for each connection. Human activity
  yields conflicting input. Interrupt cancels current work; new attempts need no
  human Resume.
- Run long programs as background jobs that outlive a call, a caller and the
  helper. After a restart, `wait` reports within a time limit whether the device
  really restarted and is ready. `diagnose` reports an installation in one place.
  Starting the helper at sign-in is opt-in.

## Install

Download a complete package from this repository's GitHub Releases. Each includes
its Python runtime and user-space dependencies. Release notes state the source,
checks and actual platform coverage; [qualification](docs/QUALIFICATION.md) separates
observations from intended contracts.

| Platform | Download | Open |
| --- | --- | --- |
| macOS Apple silicon / Intel | `amplifier-reach-<version>-macos-arm64.dmg` / `amplifier-reach-<version>-macos-x86_64.dmg` | Copy **Amplifier Reach.app** into Applications and open it. |
| Windows x64 / ARM64 | `amplifier-reach-windows-x86_64.zip` / `amplifier-reach-windows-arm64.zip` | Extract the whole folder, then open `amplifier-reach.exe`. WSL is optional. |
| Linux x64 / ARM64 | `amplifier-reach-linux-x86_64.tar.gz` / `amplifier-reach-linux-aarch64.tar.gz` | Extract the whole folder, then run `amplifier-reach`. |

Its control panel is one page. It shows which assistant is working and lets
you interrupt it, lists the assistants that are connected, and lists the Edge
profiles found here; on Windows, **Set up** beside a profile connects it for
you. **Connect an assistant** gives you one short message to hand to an
assistant, whether it runs on this computer or on another one. A packaged
installation [updates itself](docs/UPDATING.md) unless that is switched off. An installing agent
can prepare the device using its existing SSH/native access and drive visible
setup controls. macOS exposes its required native grants; browser-only work can
proceed while native setup is unfinished. [Agent setup](docs/AGENT_SETUP.md) covers
local/remote installation, extension sideloading and a verified first operation.

Microsoft Edge is preferred. If unavailable, separate browser sessions can use
Playwright Chromium, explicitly reported as a fallback. Linux ARM64 may use
Chromium. Existing signed-in profiles use the bundled companion extension; it
attaches debugging only for capabilities that need it.

For Python development and scripts, use the locked source environment:

```sh
git clone https://github.com/bkrabach/amplifier-smart-tool-reach.git
cd amplifier-smart-tool-reach
uv sync --frozen
uv run --frozen amplifier-reach serve --open --remote
```

Run Python scripts with that checkout's interpreter. General unconstrained pip
resolution does not apply `uv.lock` or its dependency overrides and is not the
qualified installation route. See [updating](docs/UPDATING.md) before replacing an
existing helper.

## Use

```python
from amplifier_reach import AmplifierReach

computer = AmplifierReach()  # private local credentials or saved default connection
page = computer.call("browser.open", {"url": "https://example.com"})["result"]["target"]
try:
    print(computer.call("browser.observe", {"target": page}))
finally:
    computer.call("browser.close", {"target": page})
```

Read `amplifier-reach --help`, a capability's `--help`, and `system.capabilities`
for the installed interface. Scripts can compose ordered batches; CLI and MCP
use the same operations. Returned receipts distinguish dispatch from application
effects. Observe the result before claiming success or replaying uncertain work.

`perform()` delegates a task to Amplifier Agent. `decide()` returns predicates,
choices and scores through configured Agent or native decision models. Images,
context continuity, partial results and optional caller budgets are supported;
there is no default total task-time/action/decision cap.

## Documentation and contribution

- [Agent installation and MCP](docs/AGENT_SETUP.md)
- [Library, browser investigation and model examples](docs/USAGE.md)
- [Update and rollback](docs/UPDATING.md)
- [Vision and contracts](contracts/README.md)
- [macOS](platforms/macos/README.md), [Windows](platforms/windows/README.md), [Linux](platforms/linux/README.md)
- [Contributing](CONTRIBUTING.md), [agent guidance](AGENTS.md), [agent skill](skills/amplifier-reach/SKILL.md)
- [Support](SUPPORT.md), [security](SECURITY.md), [Code of Conduct](CODE_OF_CONDUCT.md)

Amplifier Reach stands alone. Host integrations consume its public interfaces.
Platform-neutral code lives in `common/`; native adapters and packaging live in
`platforms/{macos,windows,linux}/`. Follow [Converge](https://github.com/microsoft/amplifier-converge):
keep intent, observable promises and actual evidence distinct. Prefer small,
complete solutions, one implementation per behavior and useful real tests.

[MIT licensed](LICENSE). Third-party names describe compatibility, not endorsement;
the license does not grant trademark rights.
