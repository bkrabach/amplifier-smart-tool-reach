# Working on Reach

Read [the vision](docs/VISION.md), [contracts](contracts/README.md), and the relevant
subtree before changing behavior. Converge keeps intent, observable promises, and
actual evidence distinct. Contracts are working agreements, not approval forms.

## Build simply

- Carry authorized outcomes through implementation, testing, repair and delivery.
  Resolve routine choices yourself. Surface a consequential contract change with
  its reason; do not invent a permission step for ordinary work.
- Prefer a small working solution. K.I.S.S. and DRY: one implementation for each
  capability, one home for shared promises, thin CLI/MCP/UI adapters. Delete dead
  code and duplication instead of adding frameworks or compatibility machinery.
- Keep platform-neutral behavior in `common/`; OS adapters in `platforms/macos/`,
  `platforms/windows/`, and `platforms/linux/`. A platform depends on the common
  interface, never another platform's private implementation. Keep platform tests
  and packaging beside that platform so future repository splits remain possible.
- Direct control must work without an AI provider. Intelligence uses the same
  ordinary operations. Never hide a paid call inside a direct operation.
- Keep target identity, input semantics, automatic activity yield, sticky Stop,
  and uncertain-outcome readback intact. No creator-only resource permissions.
- Errors should tell an agent what happened and how to continue. Preserve useful
  partial results; do not report a dispatch as an observed application result.

## Develop and verify

Clone this repository and run `uv sync --extra dev --frozen`, then
`uv run pytest` and `uv run ruff check common platforms tests`.
Use `uv run reach --help` and the capability help for current usage.

Use dedicated windows/profiles/private desktops and synthetic data for tests.
Native platform claims require actual installed-platform evidence. Tests should
catch broken behavior rather than repeat implementation. Run focused checks first;
expand when a change or failure warrants it. A faster incorrect result is a failure.

Keep secrets, user screenshots, device addresses, signing identities and private
state out of Git. Store task evidence privately and publish only sanitized results.
State/caches belong in user state directories, never beside installed code.
Clean up temporary test resources; preserve intentionally retained sessions.

## Deliver

Binary installs and source packages belong in this repository's GitHub Releases.
The public site is `site/`, deployed to this repository's GitHub Pages. Keep version
metadata consistent, build from recorded source/dependency identities, test the
packaged artifacts, and publish honest platform/provider coverage. Update agent
help and usage examples in the same change as the interface they describe.
