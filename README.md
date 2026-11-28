# Reach

A planned Amplifier Smart Tool for using browsers and desktops on local devices,
remote devices, and separate automation environments.

Reach is in research and design. There is no implementation or installable release
yet. The project will use [Amplifier Converge](https://github.com/microsoft/amplifier-converge)
to agree on its vision and contracts before implementation.

The intended direction includes:

- Ordinary library and CLI operations that agents and scripts can call directly.
- Optional natural-language tasks powered by Amplifier Agent, with configurable
  providers, models, and independently callable decision functions.
- Windows, macOS, and Linux targets, including headless Linux environments.
- Both existing signed-in desktops/browsers and separate automation environments.
- Local, LAN, Tailscale, and other user-configured connections, including callers
  running inside containers.
- Background work wherever supported, considerate sharing of interactive devices,
  and an explicit Stop that persists until resumed.
- Simple device setup and downloadable companions.

Current research is resolving coexistence, headless browser and desktop behavior,
and initial distribution. Vision and contracts will be drafted after those choices
are settled and reviewed before implementation.

See the [coexistence, headless Linux, and distribution research](docs/research/coexistence-and-headless.md)
for current findings and proposed behavior.
