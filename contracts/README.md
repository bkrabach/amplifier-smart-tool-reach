# Contracts

These contracts follow [Converge](https://github.com/microsoft/amplifier-converge):
state the desired outcome and dependable connections, leave routine construction
choices flexible, and compare real results with the promises.

| Contract | Owns |
| --- | --- |
| [Connections](device-connections.md) | Setup, pairing, identity, reachability and revocation. |
| [Control](control-and-scripting.md) | Direct operations, targets, observations, scripts and result semantics. |
| [Coexistence](coexistence-and-recovery.md) | Human activity, conflicts, activity indication, interruption and recovery. |
| [Intelligence](intelligence-and-decisions.md) | Optional agent tasks, decisions, model selection and usage. |
| [Platforms](platforms-and-environments.md) | Native targets, browser contexts, containers and private desktops. |
| [Delivery](verification-and-delivery.md) | Packaging, installed verification, performance and releases. |

Each promise has one home. These are responsibilities within one product, not six
services or repositories. `common/` and `platforms/<os>/` keep code separable while
sharing contracts. A future split must preserve the same public behavior.

Change a consequential promise explicitly with its reason and affected callers.
Routine choices and repairs within the agreement do not need another approval.
A source test, research result or implementation shortcut cannot silently narrow
the contract. Record shipped limitations and actual qualification separately.
