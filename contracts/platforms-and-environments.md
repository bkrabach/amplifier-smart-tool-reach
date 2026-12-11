# Platforms and environments

Native Windows, macOS and Ubuntu/Linux are targets. Publish actual qualified OS,
architecture and backend coverage; signed-in sessions and private environments
are equally important.

| Target | Promise |
| --- | --- |
| Windows | Native helper works without WSL; WSL/container callers reach that Windows helper explicitly. |
| macOS | Signed app with stable OS identity, guided grants and updates preserving pairings/permissions where the OS permits. |
| Linux desktop | Explicit display/session; X11 and Wayland claims require their own evidence. |
| Headless Linux | Browser-only needs no desktop; a named private desktop supports native apps and dialogs. |

Use Microsoft Edge when installed, preserving explicit browser selection. Existing
signed-in profiles use a companion extension and optional debugging capabilities;
independent work can use a separate browser/profile. Browser-only mode does not
silently request full desktop authority.

Ship the fixed-identity extension directly with repository releases, not browser
stores. Install/register its native connection and assist supported per-profile
sideloading. On Windows the helper does that sideloading itself on request
(`browser.extension.load`, **Set up** on the first screen): through Edge's own
Extensions page, with its ordinary desktop operations and no model, yielding to
the person and ending on Interrupt. It reports a profile as connected only after
that profile's handshake; otherwise it says what remains to be done by hand and
leaves its window for the person. Elsewhere an authorized native agent may
operate the visible setup controls. Do not
modify protected browser preferences or claim universal silent off-store install.
Keep one stable managed folder; validate candidate bytes, flush retained evidence,
reload the extension without refreshing tabs, then verify profile/build identity.

Private Linux desktops can be created, listed, reconnected, viewed and closed.
Apps survive caller/viewer disconnect. Viewer input follows coexistence rules;
disconnect is not cleanup. UI separation is not filesystem/network isolation.

Container callers explicitly select container runtime, parent helper or remote
helper. A bare container is not a desktop. Other tools may provide environments;
Amplifier Reach need not become a VM manager. Unlock/preboot and hosted relay are
later extensions. Report enforced OS/organization policy accurately.
