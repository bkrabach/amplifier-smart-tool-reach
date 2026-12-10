---
name: amplifier-reach
description: Use Amplifier Reach for local or remote browser and computer control, existing Edge profiles, performance investigation, private desktops and optional model-backed UI tasks.
---

If Amplifier Reach is already installed on this computer, connect yourself with
the installed program and follow what it prints:

```sh
amplifier-reach connect --name "<the assistant you are>"
```

Otherwise install a [released binary](https://github.com/bkrabach/amplifier-smart-tool-reach/releases)
or use Git and uv for the qualified source installation:

```sh
git clone https://github.com/bkrabach/amplifier-smart-tool-reach.git
cd amplifier-smart-tool-reach
uv sync --frozen
uv run --frozen amplifier-reach --help
```

Follow the installed `amplifier-reach --help` and the selected capability's
`--help` for prerequisites, setup, arguments, results and recovery.
