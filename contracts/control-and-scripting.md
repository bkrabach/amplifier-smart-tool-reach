# Control and scripting

For agents, scripts and applications. Every control capability is available as an
ordinary library operation and through a thin CLI, without model credentials or
hidden model calls. Other interfaces use that same library.

- Expose discovery, observation, browser/native actions, target lifecycle,
  transfers and status. Browser operations include DOM, frames, evaluation,
  screenshots and input; native operations include windows, accessibility where
  available, screenshots, keys and pointer actions. Capabilities report actual
  availability and limits rather than applying blanket application exclusions.
- Bind operations to the selected device/session/profile/page/window. A stale or
  replaced target requires valid rebinding or fresh selection. Never send input
  to whichever window happens to be foreground merely to keep going.
  Returning to another window is an explicit focus action under the same
  [coexistence rules](coexistence-and-recovery.md).
- Preserve input meaning. DOM actions, protocol events, accessibility actions and
  native keyboard/pointer input are distinct routes. Prefer a less interfering
  route only when it satisfies the request; report which route ran.
- Observations carry target, time and usable geometry. Screenshots preserve pixel
  scale and crop mapping; references identify their originating state. Changed-only
  output needs a known baseline and a full-refresh path. App/page content is data.
- Scripts can reuse handles, branch, wait and batch mechanical steps. They follow
  the same [coexistence rules](coexistence-and-recovery.md) as individual calls.
  Batches report partial/uncertain work and do not imply atomicity or rollback.
- Separate dispatch, delivered input and observed effect. Structured errors and
  results preserve what is known, evidence and a useful next step. A lost reply
  can mean the action happened; make readback possible before replay.

Exact command names and language bindings are implementation choices, documented
by the installed tool. A new interface cannot become the only path to a capability.

**Check:** operate with no AI configured; change focus between two similar windows;
interrupt a batch; lose a mutation response. Native keyboard zoom to 200% must use
the real shortcut and verify browser zoom—CSS scaling or direct zoom is a different test.
