# Coexistence and recovery

Independent work continues; conflicting work yields. Interrupt ends current work,
not future authority. These rules apply to direct, scripted and model-backed use.

- Prefer background or private-session operations. Coordinate actual conflicts:
  target mutation, focus, clipboard or global input. Human activity on an unrelated
  tab need not block a background read. State broader backend limits honestly.
- Before foreground input, wait for idle. Human keyboard/mouse activity requests
  cancellation at the next cancellable boundary. Release held keys/buttons and
  avoid restoring stale focus or clipboard over a newer human change.
- Ordinary activity clears automatically. Re-observe before continuing; synthetic
  input must not indefinitely pause its own task. Report yielded/no-input separately
  from interrupted/partially delivered input.
- Bounded drag and leased holds release on completion, error, interruption,
  transport EOF and catchable process termination. An independent, operation-fenced
  deadman releases at the requested duration plus 250 ms even if the action thread
  is blocked. No software cleanup can run after SIGKILL, power loss or an OS failure.
  Optional mouse jitter tolerance (0–8 display pixels, default zero) applies only
  during bounded drag/mouse holds: tagged Reach events remain excluded; only
  physical movement within both the anchor radius and cumulative operation-wide
  motion budget is ignored. Any physical click, scroll or keyboard event still
  interrupts immediately. Zero tolerance preserves ordinary activity attribution.
- Interrupt cancels affected active and queued work, including background jobs
  in its scope. A job otherwise outlives its caller; the dashboard shows the
  person each running job's command and stops one on request. Late requests from that work
  cannot revive after idle, reconnect or restart. Preserve only cancellation and
  outcome information needed for correctness; no durable stopped latch or required
  human Resume. A fresh attempt may be initiated autonomously after idle/readback.
- Already delivered effects cannot be recalled. Settle held-input cleanup before
  another operation uses the same input lane. Return partial or uncertain effects
  and make readback possible before retry; never promise arbitrary exactly-once UI.
- Show actual working/waiting/cancelling activity without taking focus or obscuring
  model screenshots. Use verified capture exclusion or a nonoverlapping/tray
  fallback. Do not hide real target pixels to conceal an indicator.
- Tell the person who is working: running work and background programs name the
  connection that started them, and each connection says when it was last used.
  The helper's own screen offers Interrupt only while there is something to
  interrupt. A browser-only caller is not told who else is connected.
- Any connected caller within its access mode can inspect, interrupt and clean up
  selected work. No creator-only ownership or separate recovery approval.

**Check:** unrelated background work; real human yield and idle retry; interruption
of queued input, held keys, a batch and a background job; no late action after reconnect; a fresh
attempt succeeds without Resume; screenshot content and user focus remain intact.
