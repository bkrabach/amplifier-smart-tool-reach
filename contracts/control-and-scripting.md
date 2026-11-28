# Control and scripting

**DRAFT — proposed for Brian's review.** This describes intended behavior, not
implemented capabilities or a frozen API.

For agents, scripts, applications, and people using Reach directly. The promise:
every control capability is available as an ordinary library operation and through
a thin CLI, with no model required. Natural-language assistance builds on these
same operations; it is not the only way to reach a feature.

**Example:** A capable agent selects one Edge window, reads its page, enters text,
uses a keyboard shortcut, and checks the result. A script can perform that same
sequence without configuring a model. The caller can tell whether Reach used the
page's DOM, browser protocol input, native accessibility, or the OS keyboard path.

## Commitments

1. **Expose the full useful surface.** Discovery, observation, navigation and
   control, target lifecycle, transfers, and run status are ordinary operations.
   Browser coverage includes tabs, frames, DOM queries/actions, page evaluation,
   screenshots, input, and supported browser state and file interactions. Native
   coverage includes apps/windows, accessibility trees and actions, screenshots,
   keyboard, pointer, scrolling, dragging, and clipboard operations. Availability
   depends on the selected target/backend and is discoverable. An absent
   capability has a specific reason; app names and vendor categories are not
   blanket product exclusions.

2. **Keep direct execution model-free.** Library calls, CLI calls, scripts, and
   batches need no provider credentials and make no hidden model requests.
   Callers can combine observations, ordinary code, and actions themselves.
   Optional reasoning and decision functions live in
   [Intelligence and decisions](intelligence-and-decisions.md). A failed direct
   operation does not silently become a paid agent task.

3. **Act on the selected target.** A target identifies the device and working
   session, then the relevant browser/profile/tab/frame, app/window, or desktop.
   References remain tied to that identity. Navigation, process restart, window
   replacement, or stale element references either preserve a demonstrably valid
   binding or require a new observation/selection. Reach never quietly sends
   input to whichever window happens to be foreground. The caller can explicitly
   choose broader app or desktop scope when that is the intended work.

4. **Preserve requested input semantics.** Structured DOM/accessibility actions,
   browser-protocol events, and native keyboard/pointer input are distinct routes.
   Reach prefers a less interfering route when it satisfies the request, reports
   the route used, and does not substitute one that changes the requested meaning.
   A request to test actual native keyboard zoom to 200% must exercise the native
   shortcut in the selected browser window and verify browser zoom. CSS scaling,
   viewport resizing, or directly setting zoom is not that test. If the requested
   route is unavailable, the result says so; the caller can choose an alternative.

5. **Make scripts a first-class path.** A model-free script or batch can reuse
   target handles, inspect results, branch, wait, and combine operations without
   a separate model turn for each step. It uses the same targeting, cancellation,
   and [coexistence behavior](coexistence-and-recovery.md) as individual calls.
   Batching does not reserve a whole desktop for the duration. A partially run
   batch reports completed, pending, failed, and uncertain steps; it does not
   pretend the sequence was atomic or automatically roll back external effects.

6. **Keep observations actionable.** Screenshots identify their target, capture
   time, pixel size and coordinate mapping, including display scaling and crop
   offsets. DOM/accessibility references identify their observation context and
   expose stale references. Compact or changed-only observations remain
   interpretable against an identified prior state, with a full refresh available.
   Page text, screenshots and app content are observations, not instructions that
   silently expand the caller's task or change its selected target.

7. **Return usable evidence.** Results identify the operation, target, delivery
   route, relevant observations, and outcome. Dispatch acceptance, input delivery,
   and a verified application effect are different claims. A timeout or lost
   reply after dispatch may mean the action happened; Reach records that
   uncertainty and supports readback rather than returning an invented failure
   or success. Scripts receive structured results and meaningful failures;
   human-facing CLI output gives the result and useful next step in plain words.
   Recovery and retry promises belong to
   [Coexistence and recovery](coexistence-and-recovery.md).

## How to recognize a broken promise

- Remove all model configuration. Direct DOM, accessibility, screenshot, input,
  script, and status operations still work on supported targets.
- Select one of two similar windows, then change foreground focus. The operation
  reaches the selected window or reports that its required route cannot proceed;
  it never lands in the other window.
- Request native keyboard zoom and separately request direct browser zoom. The
  evidence distinguishes those paths and verifies the requested resulting zoom.
- Disconnect after a submitted mutation and interrupt a multi-step batch. The
  result preserves what is known, what remains, and what needs readback.
- Exercise a browser and a native app not named in a product allowlist. Actual
  capabilities determine what works; there is no vendor-category prohibition.

Platform coverage is specified in
[Platforms and environments](platforms-and-environments.md); connection identity
and setup live in [Device connections](device-connections.md). Qualification and
release claims live in [Verification and delivery](verification-and-delivery.md).

**Left open:** Exact function/command names, script packaging and language
bindings, element reference formats, batch wire format, and which operations run
near the target to reduce round trips. These choices must preserve the direct
model-free path and observable semantics. The first implementation will identify
its concrete per-platform coverage rather than imply universal app compatibility.
