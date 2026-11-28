# Verification and delivery

**DRAFT — proposed for Brian's review.** The journeys below are proposed acceptance evidence. None is a claim that an unimplemented Reach release has passed.

## Who relies on this

People installing Reach and agents embedding it need an honest account of what the delivered product can do. Contributors need checks that catch broken promises without turning ordinary development into a repeated approval process.

This contract owns evidence and distribution. Behavior is defined in [device connections](device-connections.md), [control and scripting](control-and-scripting.md), [coexistence and recovery](coexistence-and-recovery.md), [intelligence and decisions](intelligence-and-decisions.md), and [platforms and environments](platforms-and-environments.md).

## Prove the installed experience

Verification progresses from focused source checks to installed journeys on the actual supported platforms. A model's completion message, successful dispatch, screenshot, mock driver or source test cannot substitute for the relevant observed outcome.

| Journey | Evidence that matters |
| --- | --- |
| Ordinary installation and pairing | A clean supported account installs the delivered companion, identifies the intended target and completes a real capture/input operation from the intended calling host. Reconnect and an ordinary update retain the correct identity and state. |
| Direct and natural-language use | The library/CLI work without a model configured. The optional Amplifier Agent path performs a task through the same operations. Supported image-capable providers receive actual usable images, not merely filenames or textual placeholders. |
| Browser and desktop work | Exercise a real web flow and native application behavior on Windows, macOS and supported Ubuntu configurations. Include genuine keyboard zoom to 200% in the selected browser window; verify the browser's actual zoom and visible result. CSS scaling does not satisfy that check. |
| Remote and separate environments | Run from a remote caller and a container caller; distinguish parent-host control from a target inside the container. Exercise headless browser work and a Reach-created private Linux desktop with viewer attach, interaction, detach and reconnect. |
| Human coexistence and recovery | Check background work, same-target human activity, foreground input where necessary, idle continuation, held-input cleanup, explicit Stop, lost responses and companion/controller restart. Confirm unrelated work continues where its effects do not conflict. |

Capture the product revision, installed artifact, platform/backend and relevant provider/model configuration alongside the actual outcome. Record failures, skips and untested claims plainly. A platform limitation stays visible until the corresponding journey passes; a Linux or simulated pass does not relabel a Windows or Mac result.

Use targeted regression checks for changes and broaden testing when the changed behavior or a discovered failure warrants it. Reuse still-applicable evidence instead of rerunning an exhaustive suite for unrelated edits. The release needs confidence in the changed installed experience, not a fixed quota of tests or repeated human permission.

## Measure usefulness

Compare direct scripts, internal-agent tasks and specialized decisions on the same tasks with observable success criteria. Include complete time to verified result, model calls and available costs, retries, failures and human effort. Setup, correction and rescue count as human effort. Unknown cost remains unknown.

Record cold/warm conditions and relevant differences between comparison runs. Do not present the fastest selected attempt as typical performance or treat faster incorrect work as an improvement. For headless/private desktop choices, measure startup, resource use, action/capture latency and viewing overhead rather than assuming a particular backend is cheaper.

## Deliver a simple, usable package

The tool has a supported Git installation path and the Smart Tool manifest/descriptor, alongside downloadable companions for ordinary users. Library, CLI, companion and optional agent-facing surfaces report their versions and compatibility clearly. Direct operation does not require model credentials.

Consumer companions include their required user-space runtime dependencies. Ordinary installation, launch and updates use Reach distribution artifacts rather than fetching Python packages from public hosting. Identify remaining OS/browser prerequisites and optional desktop downloads before claiming a standalone install; the developer Git installation path may have different prerequisites. Qualify the consumer install and update path with public Python hosting unavailable. This does not promise all optional components or OS packages are already present or usable offline.

For macOS, reuse the authorized Developer ID signing/notarization route and keep Reach's own stable app identity. Check actual certificate/profile availability when producing the artifact. Signing does not replace native OS capture/input grants.

For Windows, a native portable download is an acceptable first delivery. Use available signing, but new certification or store enrollment is not a prerequisite to early releases. Legitimate warning continuation is acceptable where the OS permits it. If Smart App Control or managed policy blocks execution, explain that condition; do not promise every warning can be dismissed or disable policy.

For Linux, a versioned archive and optional prepared image are acceptable. Headless use does not require a GUI installer or signing enrollment. State the supported distro/architecture and real system prerequisites. Avoid adding a packaging dependency, such as FUSE, unless it improves the delivered experience.

Publish versioned artifacts with integrity information and concise installation/update instructions. Check the installed artifacts, not only the source tree. Updates preserve target identity, retained sessions where supported and explicit Stop state; an interrupted update has a recoverable previous installation or an actionable recovery path.

## Choices left open

Exact artifact formats, CI provider, conformance tooling, supported version matrix and measured performance targets follow the implementation experiments. A custom kernel driver, app-store release, large certification program and general fleet updater are not initial requirements. This contract adds no separate approval step to routine implementation or testing within agreed scope.
