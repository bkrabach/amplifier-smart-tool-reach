# Platforms and environments

For people selecting where work runs. Native Windows, macOS and Ubuntu/Linux are
first-release targets; state the qualified versions, architectures and backends.
Existing signed-in sessions and separate environments are equally important.

| Target | Promise |
| --- | --- |
| Windows | Native helper works without WSL. A WSL caller can also reach it. |
| macOS | Stable app identity and guided capture/input grants; normal updates preserve identity. |
| Linux desktop | Explicit display/session and capability reporting. X11 and Wayland claims require their own evidence. |
| Headless Linux | Browser-only work needs no desktop. Reach can create a private graphical desktop for native apps. |

A caller can choose an existing browser or a separate profile. Preserve that
choice across reconnects. Browser viewport streaming is not a promise of native
chrome or seamless conversion from a headless browser to a visible one.

Reach can create, list, reconnect to and close a named private Linux desktop.
Its windows, focus and input are separate from the physical desktop. Applications
survive caller/viewer disconnects. Viewing does not interrupt work; viewer input
follows [Coexistence](coexistence-and-recovery.md). The task can prepare this
runtime without another routine approval when no particular existing session is
required. Make temporary versus retained lifetime clear; disconnect is not cleanup.

A private screen is UI separation, not filesystem/process/network isolation.
Containers or VMs may supply additional isolation. Reach works standalone and can
also use environments provided by other tools without becoming a VM manager.

A container caller explicitly selects its own runtime, parent-host helper, or
remote device. A bare container is not a desktop. Missing dependencies or unsupported
features produce a specific remedy; do not silently switch accounts or targets.

Signed-in interactive sessions and Reach-created Linux sessions come first.
Unattended unlock/preboot support comes later. Exact backends and packaging remain
flexible. Enforced OS/organization policy is reported accurately rather than disabled.
