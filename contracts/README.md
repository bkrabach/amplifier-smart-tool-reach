# Reach contracts and review guide

**Draft set — November 28, 2026. Awaiting Brian's review and alignment.**

These contracts apply [Converge](https://github.com/microsoft/amplifier-converge/tree/9c785283c6ef16782ad7847e3ef3ddc8ac7e6462)
to Reach. The [vision](../docs/VISION.md) explains the experience we want; the
contracts state what callers and people should be able to rely on. They describe
proposed behavior, not completed implementation or passing tests.

## Read by responsibility

| Contract | Authoritative home for |
| --- | --- |
| [Device connections](device-connections.md) | Setup, pairing, device identity, local/remote routes, caller connection, revocation. |
| [Control and scripting](control-and-scripting.md) | Public control operations, target identity, observations, direct scripts, results and action semantics. |
| [Coexistence and recovery](coexistence-and-recovery.md) | Conflicts, human activity, idle continuation, sticky Stop, scoped Resume, interruption and cleanup. |
| [Intelligence and decisions](intelligence-and-decisions.md) | Optional Agent tasks, independently callable decisions, model configuration, budgets and AI results. |
| [Platforms and environments](platforms-and-environments.md) | Supported environments, private Linux desktops, browser contexts and container relationships. |
| [Verification and delivery](verification-and-delivery.md) | Installation and distribution, evidence needed to claim support, installed journeys and performance comparisons. |

These are responsibility boundaries within one product, not a requirement for six
packages, services, or repositories. The ordinary control library, target helper,
CLI/adapters, and optional intelligence can share one repository and release
until a real need justifies separation.

## Direction already given

Brian chose Reach and its public repository, local and remote use, direct tools
alongside optional Amplifier Agent intelligence, and Windows/macOS/Linux targets.
Existing signed-in sessions and separate environments are both first-release
priorities. He explicitly approved Reach creating its own private Linux desktop
when needed. Existing network routes lead; unattended unlock and a hosted relay
are future extensions. He requested background operation where possible,
automatic yielding and idle retry, and an explicit Stop that persists.

Those decisions authorize this drafting work. They do not imply acceptance of
every proposed detail below. No product implementation is authorized by saving
or publishing this draft set.

## Choices to inspect in this draft

- **Coexistence:** coordinate at the smallest scope the backend can actually
  distinguish, then use temporary shared-input access only when needed. A private
  desktop has its own activity; an unrelated physical desktop should not pause it.
- **Connection:** a model-free device helper and common short-code/QR pairing,
  with optional native authentication. Pairing establishes access; the user's
  network route supplies reachability.
- **Recovery:** any caller with access to the selected work can manage it.
  Temporary activity never becomes a fresh permission requirement. Uncertain
  action outcomes trigger observation before replay.
- **Private desktops:** Reach supplies creation and lifecycle for its own Linux
  sessions, with reconnectable state and an optional view. A virtual screen alone
  does not isolate files, processes, or the network.
- **Intelligence:** typed decisions are separate from the full agent loop; model
  and provider choices are explicit, and speed/cost claims include verification
  and the work people had to rescue.

Exact transport and driver libraries, desktop stack, API spellings, supported OS
version floor, idle thresholds, and internal module layout remain implementation
choices to qualify. The contracts explain where changing those choices would
affect a promise. They do not require another approval for every routine choice
once implementation is authorized.

## Keeping the agreement useful

After alignment, record the accepted document revision and any exceptions here.
Today there is no accepted contract revision. A later implementation or test
result must not silently narrow the promises. Propose a consequential change in
its owning contract with the reason and affected callers; hold only work that
depends on the unresolved change.

Keep research, agreed behavior, and observed results distinct. The
[research note](../docs/research/coexistence-and-headless.md) links current sources
for the background-control, headless, and signing proposals. Actual platform and
model qualification will be recorded separately once implementation begins.

The direct-library and optional-intelligence design also draws on the
[Smart Tool specification](https://github.com/microsoft/amplifier-smart-tools/tree/d2651f45f5d9e2bca262dc93c9fa71de1fccbd73/spec)
and [Amplifier Agent](https://github.com/microsoft/amplifier-agent/tree/74e39115d9821924ab7b01c65c1f448521b6e24e).
The [Browser Use scripting approach](https://github.com/browser-use/browser-use/tree/456ff150afb8fd09fc32db1a0d4d64bd85c505cd)
and [narrow decision experiments](https://github.com/browser-use/jev-ultrafast/tree/cf3c406f0fc4becff8986ed4d4d37b7b9f102e45)
inform the performance proposals; their demonstrations are not Reach benchmarks
or commitments to use those implementations.
