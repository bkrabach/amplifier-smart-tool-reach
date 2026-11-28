# Reach vision

**Draft for Brian's review — November 28, 2026.** This describes the intended
product. Implementation begins after alignment on the vision and contracts.

A person should be able to ask an agent to use an app and get the work done,
whether the app is on their laptop, another computer, or a separate environment.
They should not need to learn which browser bridge, computer controller, model,
or operating-system workaround makes the request possible. They should be able
to keep using their own computer while that work proceeds.

Reach gives people, agents, and scripts one way to work through browsers and
desktops. It can read a page, inspect a native window, use the keyboard, move files
needed for a task, and check the result. A capable calling agent can use every
control operation directly, bring its own reasoning, and compose ordinary code
into repeatable workflows. A person or a less capable caller can describe the
outcome and let Reach's optional intelligence carry the task through. Both paths
use the same capabilities and return results the caller can inspect.

Connecting should feel like adding a familiar device. Download the helper, follow
the platform's setup prompts, pair it, and choose the device and working context
by a recognizable name. Reach should finish setup with a successful operation
from the caller that will actually use it. A running helper that the agent cannot
reach is not a completed setup. The same experience should work locally, over
LAN or Tailscale, and over another connection the person already provides. A
caller inside a container or WSL can reach the parent device or another target
without confusing its own environment with the desktop being controlled.

Existing signed-in apps and separate working environments are equally important
from the first release. Use the person's current browser when their session is
needed. Use a separate browser when the work benefits from its own state. On a
headless Linux machine, Reach can run a browser without a desktop, or create a
private desktop when the task needs native apps, dialogs, and keyboard input.
The person can open a view of that desktop, help, and leave the work running.
Reach stands alone; test systems such as Digital Twin Universe and Reality Check
can also supply environments for it to use.

Sharing a machine must work in practice. Reach should do as much as possible
without taking focus or using the person's pointer, keyboard, or clipboard.
Independent work continues. Conflicting work yields when the person acts and
continues automatically after idle, with a fresh look at what changed. An
explicit Stop means stop until a deliberate Resume. A scoped “go ahead” through
a connected calling agent must be able to reach the controller; the person
should not have to run a Terminal command or find the chat that created the work.

Reach should become faster and cheaper as work becomes familiar. Mechanical
steps run as code. Narrow decisions can use a suitable small model, while planning,
writing, visual interpretation, and difficult recovery can use other configured
models. Results and observations are reused when still valid. The benefit must
show up in verified outcomes, total time, model cost, and less human rescue—not
just an impressive demonstration or a fast intermediate action.

## Deliberate bets

We choose a standalone library with thin CLI and integration surfaces, a
model-free helper on each target, and Amplifier Agent for optional internal
intelligence. Specialized decision functions are also available independently.
The legacy browser, computer-use, UI-use, and decision projects inform this
design; Reach does not require those projects at runtime. Mature browser and OS
libraries remain implementation options.

We start with Windows with or without WSL, macOS, and qualified Ubuntu/Linux
configurations. Signed-in interactive sessions come first. Unattended sign-in and
unlock are a later extension; a Reach-created headless Linux session is already
part of the first release. Our own internet relay is a possible later convenience,
not a requirement for initial use. Broad VM management is outside Reach's job.

Keep the system small enough to understand and repair. Begin in one repository,
reuse existing signing infrastructure, and avoid setup services or coordination
machinery that cost more attention than they save. We assume structured browser
and native interfaces can cover much useful background work; the remaining
foreground actions must earn their place through platform testing.

## What success looks like

A person connects a device, delegates real work, continues using their computer,
and receives a checked result. An agent can discover and use the installed tools
without asking that person to repair the connection. The same task can become a
direct script or use Reach's intelligence. Interruptions, reconnects, and Stop
behave predictably. The [contracts](../contracts/README.md) make those promises
specific enough to test and challenge.
