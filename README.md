# Reach

Use browsers and desktops on this device, another device, or a private Linux
desktop that Reach creates for the work.

Reach is a planned **Amplifier Smart Tool**. Agents and scripts can use ordinary
control tools directly. People and agents can also ask for an outcome in natural
language, using Amplifier Agent and configurable decision models under the hood.

**Design draft — November 28, 2026.** There is no implementation or installable
release yet. Brian has selected the product direction and requested these drafts;
the vision and contracts await his review and alignment before implementation.

## Read the proposal

Start with the [vision](docs/VISION.md), then the [contracts and review guide](contracts/README.md).
The contracts cover connections, direct control, sharing a device, intelligence,
platforms, and verification. Each promise has one home.

The proposed first release includes:

- Local and remote use on Windows, macOS, and Ubuntu/Linux, including headless Linux.
- Existing signed-in desktops and browsers, separate browser environments, and
  Reach-created private Linux desktops.
- Callers running on a device, in WSL, or inside containers, with an explicit choice
  of the host or remote target to control.
- Existing LAN, Tailscale, and other user-configured connections, with simple pairing.
- Background work where supported, automatic yielding and idle continuation for
  conflicting work, and an explicit Stop that stays stopped until deliberately resumed.
- Downloadable device helpers and direct library/CLI operations that need no model.
- Optional natural-language tasks and reusable decision functions with configurable
  providers and models.

The design follows [Amplifier Converge](https://github.com/microsoft/amplifier-converge):
agree on the experience and dependable promises, leave routine construction choices
flexible, and check real outcomes. See the [research](docs/research/coexistence-and-headless.md)
for sources behind the coexistence, headless, and distribution choices. Research
findings and draft promises are not evidence of working Reach capabilities.
