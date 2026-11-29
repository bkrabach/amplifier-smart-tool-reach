# Coexistence and recovery

For people sharing a device and every caller. Independent work continues;
conflicting work yields automatically. Explicit Stop stays stopped.

- Prefer background or private-session actions. Coordinate only actual shared
  effects: target mutation, app focus, clipboard or global input. Use the smallest
  scope the backend can distinguish and report broader limitations honestly.
- When global foreground/input is necessary, wait for idle. Native input may bring
  the selected window forward and leave it there. Each call releases held input
  and its action lock; it does not automatically restore the previous focus.
  Human input requests immediate cancellation at the next cancellable boundary;
  release held keys/buttons. Already delivered OS events cannot be undone.
  Do not restore stale focus or clipboard content over a newer human change.
- Ordinary activity is temporary. Once quiet, re-observe and continue within the
  existing task. Own synthetic input must not cause an endless activity pause.
  Unrelated apps and private desktops remain available.
- Stop is durable for the selected task, target or device, including queued input.
  Idle, reconnect and helper restart do not clear it. Status, held-input release
  and explicitly requested cleanup remain available. A deliberate scoped Resume
  clears the corresponding Stop; an older Resume cannot clear a newer Stop.
- Integrated chat Resume reaches the helper without a terminal or another approval
  screen. Report its actual acceptance. A genuinely ambiguous target or unavailable
  connection is a concrete problem, not a reason to repeat a clear permission request.
- After uncertain effects, inspect actual state before replay. Reconnection does
  not duplicate acknowledged work. Do not promise exactly-once effects in arbitrary apps.
- Any caller with device access can inspect, stop, resume or clean up the selected
  work without creator permission. Prevent conflicting simultaneous actions without
  permanent creator ownership. Report remaining in-flight or uncertain work.

Idle timing, sensors and scheduling remain implementation choices. Tests must
show their limits rather than claim perfect activity detection or instant preemption.

**Check:** unrelated typing continues; same-target typing yields and later resumes;
interrupted drag releases buttons; Stop survives restarts; stale Resume loses;
readback prevents a repeated click; a second caller can recover the work.
