# Coexistence and recovery

**DRAFT — proposed for Brian's review.** This is the canonical home for yielding,
idle continuation, Stop/Resume, conflicting work, and interrupted-action recovery.

For people sharing a device with Reach and every caller issuing actions. The
promise: useful background and private-session work continues whenever it can
coexist with the person. Ordinary activity causes a temporary yield where needed;
an explicit Stop remains stopped until deliberately resumed.

**Example:** Reach works in a background browser while a person writes in another
app. If the person edits that same browser target, Reach yields conflicting work,
then reads the changed page and continues once it is idle. If the person says
“Stop,” waiting longer, reconnecting, or restarting a worker does not resume it.

## Commitments

1. **Coordinate actual conflicts.** Prefer suitable background operations and
   private browsers/desktops. Independent targets can work concurrently; activity
   on an unrelated physical desktop does not pause a private Linux desktop.
   Coordinate only the resources an operation actually shares: a document's
   mutations, app focus, clipboard, or native foreground/input. A backend that
   only distinguishes app-level activity may yield at app scope and must say so.
   There is no session-long desktop reservation by default.

2. **Use shared foreground briefly.** When an operation truly needs the person's
   foreground, pointer, or keyboard, wait for idle automatically, then perform a
   short action or group and release that use promptly. Physical user input
   causes an immediate cancellation request; injection stops at the next
   cancellable boundary and held synthetic keys/buttons are released. An event
   already accepted by the OS cannot be retracted. Reach never restores an old
   foreground window over the person's deliberate switch. Clipboard restoration
   never overwrites a newer user copy.

3. **Let ordinary activity clear itself.** Human activity, temporary focus loss,
   and a busy target are transient conditions, not durable Stops or requests for
   new permission. Once the affected scope is quiet, Reach re-observes and
   continues within the task's existing intent. It does not blindly replay a
   gesture against changed UI. Its own synthetic input must not create an
   endless human-activity pause; uncertain activity attribution is reported and
   handled at the affected scope. Independent work remains available while a
   target waits.

4. **Make Stop durable and scoped.** Explicit Stop applies to the task, target,
   or device the person selected and prevents further task execution in that
   scope, including queued input. Status, releasing held input, and explicitly
   requested cleanup remain available without resuming the task.
   It persists through idle, caller disconnect, reconnection, and worker/helper
   restart. Cancelling one caller does not silently cancel unrelated tasks.
   An explicit scoped Resume clears the corresponding Stop; a delayed Resume
   from before a newer Stop cannot clear that newer Stop. Resume never broadens
   the selected scope or silently chooses a replacement target.

5. **Connect chat intent to the controller.** In an integrated chat, a clear
   “go ahead” or Resume for the identified task/target reaches the device helper
   and resumes that scope without a Terminal command or a separate approval
   screen. An ordinary activity yield needs no Resume at all. The host reports
   whether the helper accepted the command; sending a chat message alone is not
   proof that control resumed. If the connection is unavailable or scope is
   genuinely ambiguous, report that concrete problem. Do not invent another
   authorization step for a clear request already made.

6. **Recover from what happened.** After a failed or ambiguous mutation, inspect
   the target and execution record before retrying. Automatically continue when
   readback establishes the remaining work; otherwise preserve the uncertainty
   and choose a way to establish state. Never equate a missing reply with
   nondelivery. Acknowledged operations are not replayed merely because a caller
   reconnects. Reach does not promise exactly-once effects in arbitrary external
   applications or rollback of everything a task changed.

7. **Allow handoff and cleanup without creator gates.** Any caller with the
   device's configured access can inspect, stop, resume, or clean up the selected
   work/resources; Reach does not require the creating agent's permission or its
   continued availability. A new caller can recover the run's actual state and
   continue it. Coordination prevents two callers unknowingly driving the same
   conflicting action; it does not give the original caller permanent ownership.
   Cleanup reports what was removed and any remaining work, including an action
   still in flight whose outcome is not yet known.

## How to recognize a broken promise

- Type in a different app while Reach edits a background tab; independent work
  continues. Type in the target, then leave it idle; conflicting work yields and
  resumes after a fresh observation without another approval.
- Use the mouse during a native drag and type during a native key sequence.
  Further injection stops promptly and no synthetic key/button remains held.
- Copy new clipboard content during a paste transaction. Recovery preserves the
  newer user content.
- Stop, restart both caller and helper, and wait beyond the idle interval. The
  selected scope stays stopped. Resume it from chat; unrelated scopes do not
  change, and a later Stop wins over an older queued Resume.
- Lose the reply to a click that took effect. Readback prevents an accidental
  second click. A different connected caller can recover and clean up the run.
- Open a viewer of an active private desktop. Viewing alone does not pause it;
  human input through the viewer yields conflicting actions in that desktop.

Action semantics and receipts live in
[Control and scripting](control-and-scripting.md). Access and device identity live
in [Device connections](device-connections.md); private-session preparation and
isolation live in [Platforms and environments](platforms-and-environments.md).

**Left open:** Idle intervals, wait/backoff defaults, contention ordering, activity
sensor implementations, and the exact Stop/Resume command representation. A task
can expose a bounded wait or reconnectable status without busy-looping. These
choices must preserve automatic continuation, persistent explicit Stop, and the
smallest practical conflict scope. Tests must state platform limits rather than
claim instantaneous cancellation or perfect physical-input attribution.
