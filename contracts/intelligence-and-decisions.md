# Intelligence and decisions

For callers using Reach's optional AI. Natural-language work uses Amplifier Agent
and the same ordinary operations described in [Control](control-and-scripting.md).
Direct control stays useful without any provider configured.

- Label model-backed capabilities in help and metadata. Missing configuration
  fails clearly for that capability without breaking ordinary tools.
- Honor the configured provider/model or explain why it cannot work. Fallback is
  explicit and reported. Qualify text, image, tool and structured-output support
  separately; a provider name is not proof of screenshot support.
- Model execution and credentials can remain on the caller. Explicit configuration
  may select roles for planning, writing, visual work or verification. Ordinary
  device operations never silently send observations to a model.
- Expose independently callable typed predicates, choices and scores. The internal
  Agent and external callers use the same decision API, with decision models
  configured independently of the task model. Validate output shape; preserve
  invalid, refused, unavailable and inconclusive outcomes. A decision itself does
  not mutate a device. A model confidence is not a calibrated probability.
- Turn mechanical work into scripts. Reuse observations, decisions and generated
  text only while their relevant inputs remain valid. Distinguish cache reuse
  from new model calls. Repair a changed step without always replanning the task.
- Declare supported limits and stop starting work when reached. Report partial
  progress, actual selection and available usage; unavailable cost is unknown,
  not zero. Already-running calls/effects may outlast cancellation.
- Verify application outcomes. Model completion alone is insufficient.
  [Stop and recovery](coexistence-and-recovery.md) apply to AI and direct callers alike.

Provider adapters, defaults and configuration spelling remain implementation
choices. Document actual shipped support and incompatible selections.

**Check:** run direct control without AI; complete a real Agent task; independently
invoke each decision type; exercise invalid output, exhausted limits, provider
failure and images. Confirm no silent substitution or lost partial results.
