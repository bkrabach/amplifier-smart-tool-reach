# Reach

**Browsers and desktops, within reach.** A standalone Smart Tool for people,
agents and scripts, locally or across devices.

[Project site](https://bkrabach.github.io/amplifier-smart-tool-reach/) ·
[Downloads](https://github.com/bkrabach/amplifier-smart-tool-reach/releases) ·
[Vision](docs/VISION.md) · [Contracts](contracts/README.md)

Reach combines ordinary browser/native control, optional natural-language tasks,
and independently callable model decisions. Windows, macOS and Linux backends
share one library. Linux can create a private desktop without a physical monitor.

## Install

Download the package for your platform from this repository's **GitHub Releases**.
The helper includes its Python dependencies. Open the application or run the
extracted `reach` executable to open its dashboard. Follow native capture/input
permission prompts. Pair another caller with the temporary code and device
fingerprint shown by the helper.

From source:

```sh
git clone https://github.com/bkrabach/amplifier-smart-tool-reach.git
cd amplifier-smart-tool-reach
uv sync --frozen
uv run reach serve --open --remote
```

Optional components:

```sh
reach setup browser        # separate Chromium browser
reach setup linux-desktop  # X11 private desktop prerequisites on Ubuntu
```

A signed-in desktop is needed for existing native apps. Private Linux sessions
can run headlessly. Unattended unlock is outside the initial release.

## Use ordinary tools

```python
from reach import Reach

r = Reach()  # local helper or saved default connection
opened = r.call("browser.open", {"url": "https://example.com", "headless": True})
target = opened["result"]["target"]
page = r.call("browser.observe", {"target": target})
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

```python
result = await r.perform(
    "Read the page and report its title", target,
    config={"provider": "openai", "model": "YOUR_MODEL"},
)
```

## Agent integration

The stdio MCP adapter uses the same paired connection:

```json
{"mcpServers":{"reach":{"command":"reach","args":["mcp"]}}}
```

It exposes control methods, discovery, Stop and scoped Resume. The optional
[agent skill](skills/reach/SKILL.md) introduces the installed help. Tool discovery
and a successful call from the intended agent complete setup.

Human activity yields conflicting work automatically; unrelated work continues.
An explicit Stop persists until deliberately resumed. Any connected caller can
manage the selected work without the original creator's permission.

## Read the docs

- [Vision and contracts](contracts/README.md)
- [macOS backend and setup](platforms/macos/README.md)
- [Common library](common/README.md)
- [Contributing](CONTRIBUTING.md) and [agent contributor guidance](AGENTS.md)

Code is split into `common/` and `platforms/{macos,windows,linux}/`, with matching
tests. These remain one product and repository; shared behavior is implemented
once. MIT licensed. Release notes distinguish actual installed qualification
from planned or unsupported combinations.
