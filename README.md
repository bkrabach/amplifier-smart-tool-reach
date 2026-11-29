# Reach

**Browsers and desktops, within reach.** A standalone Smart Tool for people,
agents and scripts, locally or across devices.

[Project site](https://bkrabach.github.io/amplifier-smart-tool-reach/) ·
[Downloads](https://github.com/bkrabach/amplifier-smart-tool-reach/releases) ·
[Smart Tools catalog](https://microsoft.github.io/amplifier-smart-tools-catalog/tools/reach/) ·
[Vision](docs/VISION.md) · [Contracts](contracts/README.md)

Reach lets a capable agent control a browser or desktop directly, or delegate a
task to Reach's own AI. Scripts and human callers use the same library and CLI.
Run it on the machine you use, connect another device, or call out from a container
or WSL. Linux can create a private desktop without a physical monitor.

| Your caller | Start here |
| --- | --- |
| An agent with MCP or command execution | [Connect your agent](docs/AGENT_SETUP.md) |
| A Python application or script | [Library and API examples](docs/USAGE.md) |
| A person setting up a device | Download below, then open Reach |

Reach works independently of Amplifier Unified. Its optional AI runs through
Amplifier Agent; ordinary control needs no model or AI account.

## Install

Download the package for your platform from this repository's **GitHub Releases**.
The helper includes its Python dependencies.

| Platform | Build targets | Open Reach |
| --- | --- | --- |
| macOS | Apple silicon: `reach-<version>-macos-arm64.dmg`; Intel: `reach-<version>-macos-x86_64.dmg` | Open the DMG, drag **Reach** to **Applications**, eject the disk image, then open Reach. |
| Windows | x64: `reach-windows-x86_64.zip`; ARM64: `reach-windows-arm64.zip` | Extract the whole folder, then open `reach.exe`. WSL is optional. |
| Linux | x64: `reach-linux-x86_64.tar.gz`; ARM64: `reach-linux-aarch64.tar.gz` | Extract the whole folder, then run `reach`. |

Download an asset listed for your selected release; `<version>` is its version
number. Its notes identify which builds are available and what was tested on each
architecture. Reach guides native
screen access setup. Use **Workspace** to view windows or open a separate browser;
use **Settings → Get pairing code** to connect an agent or another device.

The [current qualification](docs/QUALIFICATION.md) links the published packages
and their checks. The vision and contracts describe the product's intended
behavior; they are not a claim that every environment has been tested.

From source:

```sh
git clone https://github.com/bkrabach/amplifier-smart-tool-reach.git
cd amplifier-smart-tool-reach
uv sync --frozen
uv run --frozen reach serve --open --remote
```

This Git checkout is also the supported Python library installation. Run scripts
with `uv run --frozen python your_script.py` from the checkout, or select its
`.venv` interpreter in your application. It includes the tested Agent dependency
revisions from `uv.lock`. General `pip install` and `uv tool install` resolution
does not apply this lock and its dependency overrides, so those are not supported
installation paths for this release. Update the checkout with `git pull
--ff-only`, then run `uv sync --frozen` again.

Microsoft Edge is the preferred browser on Windows, macOS and Linux x64. Install it
on the **target device** from [Microsoft's download page](https://www.microsoft.com/edge/download).
Reach detects an existing Edge installation and opens a separate profile for its
work. If Edge is unavailable, Reach reports its use of Playwright Chromium.
Linux ARM64 targets use this Chromium fallback; it is a different browser
build, not Edge. See [browser selection](docs/USAGE.md#browser-selection) to require
Edge explicitly or select a custom installation.

Optional setup:

```sh
reach setup browser        # reuse installed Edge; otherwise install Chromium fallback
reach setup linux-desktop  # X11 private desktop prerequisites on Ubuntu
```

For a Git installation, prefix these and subsequent CLI commands with
`uv run --frozen`, or activate the checkout's `.venv` first.

A signed-in desktop is needed for existing native apps. Private Linux sessions
can run headlessly. Unattended unlock is outside the initial release.

## Use ordinary tools

```python
from reach import Reach

r = Reach()  # local helper or saved default connection
opened = r.call("browser.open", {
    "url": "https://example.com", "headless": True,
})
target = opened["result"]["target"]
try:
    page = r.call("browser.observe", {"target": target})
    print(page)
finally:
    r.call("browser.close", {"target": target})
```

Direct operations need no model. Run `reach --help`, `reach methods`, and
`reach call --help` for the installed interface. Call the library when composing
scripts. A mutation receipt distinguishes delivery from the application's effect;
observe the result before claiming success or retrying uncertain work.

## Add intelligence

`Reach.perform()` uses Amplifier Agent with your configured provider/model.
`Reach.decide()` exposes typed predicates, choices and scores independently of a
full task. Models can differ by purpose. Explicit model selection is honored;
unsupported combinations and unknown costs are reported.

See [model configuration and runnable examples](docs/USAGE.md#models-on-the-caller)
for both interfaces. Credentials and models belong on the calling machine; the
target helper performs the requested device operations.

## Agent integration

The [agent setup guide](docs/AGENT_SETUP.md) covers local and remote connections,
executable paths for each platform, MCP configuration and a first working call.
The stdio and authenticated HTTP MCP adapters expose direct operations, discovery,
Stop and scoped Resume.
Natural-language tasks and decisions are available through the library and CLI.
The optional [agent skill](skills/reach/SKILL.md) introduces the installed help;
it does not install or connect a tool by itself.

Human activity yields conflicting work automatically; unrelated work continues.
An explicit Stop persists until deliberately resumed. Any connected caller can
manage the selected work without the original creator's permission.

## Read the docs

- [Usage and API examples](docs/USAGE.md)
- [Connect your agent](docs/AGENT_SETUP.md)
- [Update or roll back a downloaded app](docs/UPDATING.md)
- [Vision and contracts](contracts/README.md)
- [Current qualification and limits](docs/QUALIFICATION.md)
- [macOS setup](platforms/macos/README.md), [Windows setup](platforms/windows/README.md), [Linux setup](platforms/linux/README.md)
- [Common library](common/README.md)
- [Contributing](CONTRIBUTING.md) and [agent contributor guidance](AGENTS.md)
- [Support](SUPPORT.md), [security reporting](SECURITY.md) and [Code of Conduct](CODE_OF_CONDUCT.md)

Code is split into `common/` and `platforms/{macos,windows,linux}/`, with matching
tests. These remain one product and repository; shared behavior is implemented
once. [MIT licensed](LICENSE). Release notes distinguish actual installed qualification
from planned or unsupported combinations.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) for development and checks, and
[AGENTS.md](AGENTS.md) for agent guidance. Reach follows
[Converge](https://github.com/microsoft/amplifier-converge): keep the shared
intent clear, build small complete paths, and compare real results with the
contracts. Follow the [Code of Conduct](CODE_OF_CONDUCT.md) in project discussions.

## Trademarks

Third-party product names and trademarks belong to their respective owners.
References describe compatibility and do not imply endorsement. The MIT license
does not grant rights to use third-party trademarks or logos.
