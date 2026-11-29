# Working on Amplifier Reach

Amplifier Reach is a standalone Smart Tool. Its library, CLI, MCP adapter and device helpers
work without an enclosing application such as Amplifier Unified. Future host
integrations consume Amplifier Reach's public interfaces; they are separate assignments.

Read [the vision](docs/VISION.md), [contracts](contracts/README.md), relevant code,
and existing work before changing behavior. We apply the
[Converge agent guide](https://github.com/microsoft/amplifier-converge/blob/9c785283c6ef16782ad7847e3ef3ddc8ac7e6462/guides/agent-guide.md):
keep intent, observable promises, and actual evidence distinct. Contracts are
working agreements, not approval forms. Converge is guidance, not a dependency.

## Carry an outcome through

- Identify the next useful result, affected promises, owner, scope and evidence
  needed to finish. Inspect the actual implementation and available tools. Resolve
  ordinary choices yourself; do not turn missing evidence into a permission request.
- Expose consequential gaps or changed promises with an example and proposed
  resolution. Use existing decisions and authority; pause only work that depends
  on a genuinely unresolved choice. Carry accepted changes to affected contributors.
- For work spanning sessions or parallel workers, use one existing issue or task
  record for ownership, dependencies, selected versions, results and next steps.
  Keep requested actions distinct from observed outcomes. Assign distinct work and
  an integration owner before parallel edits; do not create a new tracking system.
- After an interruption or lost response, inspect the run and its effects before
  retrying. Preserve useful partial work. When an approach stops producing evidence,
  change it or report a concrete blocker and the next useful action.

## Build simply

- Prefer a small working solution. K.I.S.S. and DRY: one implementation for each
  capability, one home for shared promises, thin CLI/MCP/UI adapters. Delete dead
  code and duplication instead of adding frameworks or speculative compatibility
  machinery. Connect a small complete path early and improve it from real results.
- Keep platform-neutral behavior in `common/`; OS adapters in `platforms/macos/`,
  `platforms/windows/`, and `platforms/linux/`. A platform depends on the common
  interface, never another platform's private implementation. Keep packaging in
  the owning platform subtree and tests in `tests/<os>/` so the boundaries stay clear.
- Direct control must work without an AI provider. Optional intelligence uses
  Amplifier Agent over the same ordinary operations. Never hide a paid call inside
  a direct operation.
- Keep target identity, input semantics, automatic activity yield, transient interruption,
  and uncertain-outcome readback intact. No persistent stopped latch or human Resume. No creator-only resource permissions.
- Errors should tell an agent what happened and how to continue. Preserve useful
  partial results; do not report a dispatch as an observed application result.

## Develop and verify

Follow [CONTRIBUTING.md](CONTRIBUTING.md) for setup and checks. Installed help is
the usage authority; use `amplifier-reach --help` and the relevant capability help before
invocation. A supported calling host needs a successful operation through that
host, not just a running helper or listed MCP tool.

Use dedicated windows/profiles/private desktops and synthetic data for tests.
Native platform claims require actual installed-platform evidence. Tests should
catch broken behavior rather than repeat implementation. Run focused checks first;
expand when a change or failure warrants it. A faster incorrect result is a failure.
Inspect the integrated result rather than relying only on a contributor's report.
Keep the promise, source/artifact version, conditions, observation and limitations
together. Reuse valid evidence with its original identity and an explicit mapping;
do not present an earlier run as a new test.

Keep secrets, user screenshots, device addresses, signing identities and private
state out of Git. Store task evidence privately and publish only sanitized results.
State/caches belong in user state directories, never beside installed code.
Clean up owned temporary resources after checking ownership, running processes,
dependencies and unpushed work; preserve intentionally retained sessions and useful
evidence. Record cleanup where the task's resources are tracked.

## Deliver

Binary installs and source packages belong in this repository's GitHub Releases.
The public site is `site/`, deployed to this repository's GitHub Pages. Keep version
metadata consistent, build from recorded source/dependency identities, test the
packaged artifacts, and publish honest platform/provider coverage. Update agent
help and usage examples in the same change as the interface they describe.

Carry authorized work through repair and delivery. A passing test does not expand
release authority, and existing release authority does not need another approval.
Do not solicit PR reviews unless the user explicitly asks. Close the loop with
what changed, what was checked, remaining limits and any next owner; fold useful
feedback into its canonical guidance or regression check.
