# Reach

Reach lets people, agents and scripts use browsers and desktops on this device,
another device, or a private environment. A person should be able to delegate
useful work and keep using their own computer without learning the machinery
behind the connection.

Every control capability is an ordinary library operation with a thin CLI. A
capable agent brings its own reasoning; a script combines steps directly. Optional
natural-language tasks use Amplifier Agent over the same operations. Independently
callable decisions can use different configured models for narrow choices,
planning, writing, visual interpretation and verification.

Connection should feel like adding a familiar device: download a helper, complete
native setup, pair, choose a recognizable target, and make a successful call from
the actual calling agent. Local, LAN, Tailscale and existing user-provided routes
come first. A caller in a container or WSL can control its parent host or another
device without confusing the caller's environment with the target.

Existing signed-in sessions and separate environments are equally important.
Use a selected personal browser when its session is needed. Use a separate browser
for independent work. On headless Linux, run a browser alone or create a private
desktop for native apps and dialogs. A person can view that desktop, help, and
leave the task running. Reach works standalone and can also use environments
provided by other tools.

Prefer background actions that preserve focus, pointer, keyboard and clipboard.
Coordinate actual conflicts: unrelated work continues, conflicting work yields,
and idle triggers a fresh observation and continuation. Explicit Stop remains
stopped until deliberately resumed. Any connected caller can deliver that Resume
or manage the work; it need not be the creator.

Mechanical work should become reusable code. Models handle decisions that need
reasoning; valid results are reused. Measure the whole outcome: correctness,
time, cost and human effort to set up, correct or rescue the task.

The first release targets native Windows, macOS and Ubuntu/Linux, including
Reach-created private Linux desktops. Unattended unlocking and a hosted internet
relay are later extensions. Keep one repository with separate common and OS
subtrees. Build small, understandable parts, reuse mature libraries where useful,
and avoid infrastructure whose upkeep exceeds its benefit.

The [contracts](../contracts/README.md) define observable promises. Release
qualification records separately what a particular artifact actually supports.
