# Platforms and environments

**DRAFT — proposed for Brian's review.** This contract describes intended first-release behavior, not capabilities already implemented or verified.

## Who relies on this

People and agents need to know where Reach can work and which desktop, browser or environment it will affect. Existing signed-in desktops and browsers, and separate automation environments, are equally important first-release experiences.

Connection identity and pairing belong in [device connections](device-connections.md). Action semantics belong in [control and scripting](control-and-scripting.md). Human activity, input conflicts and Stop belong in [coexistence and recovery](coexistence-and-recovery.md).

## Platform promise

Reach supports native Windows, macOS and Ubuntu/Linux targets, including Linux machines without a physical monitor. Supported OS versions, architectures, desktop configurations and browser versions are stated with each release. A broad platform label does not imply every compositor, application or privileged screen works.

| Target | Observable behavior |
| --- | --- |
| Windows | The companion works on Windows without WSL installed. A caller inside WSL can reach that native companion and the same Windows desktop. WSL is an optional calling environment, not the desktop-control runtime requirement. |
| macOS | A native companion has a stable app identity and a guided setup for the OS capture/input permissions it actually uses. Ordinary updates preserve device identity and established grants where macOS allows. |
| Ubuntu/Linux desktop | The companion identifies the active display/session and reports the available capture and input capabilities. X11 and Wayland configurations receive explicit qualification; success through browser protocols alone is not a native Wayland pass. |
| Headless Linux | Browser-only work does not require a desktop stack. When native windows are needed, Reach can create and retain its own private graphical desktop without a physical monitor. |

The first release operates in an available user session or a Reach-created session running as the chosen OS user. Unattended sign-in, unlocking an existing desktop and preboot access are later work. The connection/session model must leave room for those additions without requiring a privileged login service in the first implementation.

## Browsers and private desktops

Reach can use a person's selected existing browser or a separate browser profile. It makes that choice visible and preserves the selected context across reconnects. A headless browser remains the light path for web work; native browser chrome, dialogs and desktop keyboard actions require a capable native target.

Reach can create, list, reconnect to and close a named private Linux desktop. Its windows, focus and input are separate from the person's existing desktop. Applications and session state survive a controller disconnect; closing the desktop is an explicit lifecycle action, not a side effect of leaving the viewer.

When the task does not require a particular existing session, Reach can prepare the appropriate headless browser or private desktop as part of doing the work, without another approval for routine environment creation. It does not silently move work that depends on a selected personal session into a fresh environment. Creation makes retention clear: a temporary environment can be cleaned up at task completion; a retained one remains available for later work. Disconnecting a viewer is neither completion nor cleanup.

A person can attach a viewer to an existing private desktop, observe it, interact with it and detach without recreating the session. Observation alone does not stop the agent. Viewer input uses the same conflict and Stop rules as other human input. Activity on an unrelated caller device does not pause this independent desktop.

A private display separates UI and input; it does not by itself isolate files, processes or networking. A container or VM can provide additional separation. Reach identifies what environment the target actually supplies rather than describing every private desktop as a sandbox.

A headless-browser viewport can be viewed and controlled when the backend supports it. That does not promise a native browser window or seamless conversion to a visible browser with all live state preserved. A headed browser in the private desktop provides that native-window experience from the start.

## Containers and environment providers

Reach works standalone. DTU and Reality Check are optional ways to provision environments and expose targets; neither is a required runtime dependency. Reach's own private-desktop launcher remains small and does not become a general VM or container manager.

A caller in a container can explicitly select its own browser/desktop, the outer host's companion, or another remote device. Parent-device control runs through a companion in the actual parent session. A reachable address or mounted socket must not silently select a different desktop. Container-contained desktop work requires its own graphical runtime; a bare container is not treated as a graphical target.

Missing graphical dependencies, unavailable display sessions and unsupported backend features produce specific capability failures with the next useful action. The caller can choose another supported mode without a new product approval ritual. An enforced OS or organization policy is reported accurately, not disabled by Reach.

## Choices left open

The native adapters, initial Linux compositor/window manager, viewer transport, browser engine packaging and precise supported version matrix remain implementation choices to qualify. Xvnc with a lightweight window manager is a first candidate, not a required architecture. GPU, audio and physical-device capabilities may be added through target capabilities without changing the meaning of a desktop session.

Evidence for these promises belongs in [verification and delivery](verification-and-delivery.md). Source research informs the choices; it does not establish that Reach has passed them.
