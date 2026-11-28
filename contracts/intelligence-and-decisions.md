# Intelligence and decisions

**DRAFT — proposed for Brian's review.** This describes intended behavior, not
implemented capability. Function names, provider configuration syntax and API
spelling remain open.

## The promise

Reach is useful as ordinary code and as a Smart Tool. Agents can operate devices
directly. People and other callers can describe an outcome and let Reach use
Amplifier Agent to carry it out. Both paths use the same device operations and
report what actually happened.

For example, a script can capture a window and press a key without any model
configuration. A natural-language request can complete a browser task. Either
caller can separately request a decision among supplied options.

## Direct operations remain ordinary tools

The full ordinary library/CLI surface is defined in
[Control and scripting](control-and-scripting.md). It remains usable without
configuring Reach's intelligence. Provider tool-call formats adapt to that
interface; they do not define what Reach can do.

Model-backed capabilities are labeled in help and machine-readable metadata.
Missing provider configuration fails clearly for that capability while ordinary
operations remain usable. Optional adapters and interfaces call the same library.

## Natural-language work uses Amplifier Agent

Reach uses Amplifier Agent as its internal runtime for natural-language tasks.
Reach supplies its ordinary tools and task context. Legacy Amplifier Browser
Bridge, computer-use, UI-use and decision projects are references, not runtime
dependencies.

The caller can configure a provider and model, supply task context and limits,
and inspect progress and the result. The selected model is honored or rejected
with a useful explanation. An explicitly configured fallback is allowed and
reported; a provider error must not silently substitute another model, provider
or account.

Planning, writing, visual interpretation and verification can use separate
configured model roles where useful, without requiring separate configuration
for an ordinary first task. Provider-specific options are applied only when
supported and reported when unavailable.

Support is qualified by capability as well as provider name. Reach reports whether
the selection supports the text, images, tools and structured results needed.
A provider listing alone does not promise screenshot-driven control. Text-only
models may use structured browser or accessibility observations where sufficient.

Model execution and credentials can remain on the caller while a target companion
performs device operations. The caller supplies or configures which observations
and context the model-backed invocation uses; ordinary control does not silently
send them to an AI provider.

## Decisions are independently callable

Reach exposes typed decision functions for predicates, choices among supplied
options and scores with declared scales. Requests identify their purpose, inputs
and valid result shape. Results either satisfy that shape or report a failure or
inconclusive outcome; free-form prose is not silently treated as a valid decision.

Decision configuration is separate from the task model. A purpose can select a
specialized decision provider/model or an ordinary model adapter. The internal
Agent and external callers share this interface. Reach owns these contracts and
connectors; the legacy Amplifier decision implementation is a reference, not a
required dependency. A decision provider may be an external service or a local
model runtime selected by the caller.

A decision request evaluates its supplied inputs. It does not itself click,
type or mutate a device. The caller chooses whether to act on the result through
the ordinary control interface. Reach records the selected backend and distinguishes
validated output from unverified assertions. A score or a model's stated confidence
does not become an empirically calibrated probability by implication.

## Spend model work where it helps

Repeated mechanical steps can become scripts with explicit inputs and expected
outcomes. The internal Agent can use them directly, ask a narrow decision when
needed, and repair a changed step without automatically replanning the entire
task. External callers have the same choices. Model use is not mandatory for
each observation or input event.

Reuse observations, decisions and generated text only while their relevant inputs
and context remain valid. A cached decision must not silently apply to a changed
page, different account or replaced target. Cache use and fresh model calls are
distinguishable in diagnostics. Warm connections, compact observations and batches
are useful implementation options; their value is measured across the whole task.

## Limits, results and uncertainty

Model-backed calls have declared limits appropriate to the operation, such as
elapsed time, model requests, actions or token usage. Reach stops starting new work
when a limit is reached and reports partial progress. It does not promise exact
preemption of an already-running provider call or external action. Available usage
is reported; unavailable cost or token data is marked unknown rather than zero.

Results distinguish completed work, partial work, failure and uncertain outcomes.
They include the selected provider/model, target, observed outcome and useful
evidence without credentials. A model saying it finished does not prove the device
reached the requested state. Failures retain useful partial results.

Activity yield, cancellation, retry and sticky Stop follow
[Coexistence and recovery](coexistence-and-recovery.md) for direct calls, scripts
and the internal Agent alike. Model reasoning cannot bypass those shared rules.

## How to recognize a working result

Run ordinary capture and input with no provider configured. Complete one
natural-language device task through Amplifier Agent using those same tools.
Invoke each decision type directly and from the Agent, and verify the configured
decision backend is used independently of the task model. Exercise invalid model
output, an unsupported image path, a provider failure and an exhausted limit;
verify accurate partial results and no silent substitution. Check delivered
provider/platform combinations under
[Verification and delivery](verification-and-delivery.md).

Exact provider coverage, first-release decision adapters, default budgets and
configuration syntax remain implementation choices to qualify and document. New
decision types may be added without changing the meaning of existing ones.
