# Device connections

**DRAFT — proposed for Brian's review.** This describes intended behavior, not
implemented capability. Command names, transport details and API spelling remain
open.

## The promise

A person or agent can select a device, connect through an available route, and use
its supported browsers and desktops. Local use, remote use and callers inside
containers share the same connection behavior.

For example, an agent in a Linux container can use Edge on a paired Mac. A local
script uses the same operations. Models and their credentials can stay on the caller.

## What callers and people can rely on

1. **A small companion provides access on the target.** Reach offers a downloadable
   companion and a guided setup flow for supported platforms. Setup explains the
   actual OS permissions needed and checks that capture and input work. Ordinary
   setup requires no developer toolchain or configuration-file editing. Platform
   delivery promises belong in [Verification and delivery](verification-and-delivery.md).

2. **Use the route the person already has.** Reach supports local connections and
   directly reachable targets over LAN, Tailscale or another user-configured
   network route. A saved address works without local discovery. Discovery, when
   available, helps find a target; it does not grant access. A container can use
   its parent's companion or another reachable target, without implicitly gaining
   host-desktop access.

3. **Linking is understandable and durable.** Initial setup uses an appropriate
   native authentication method or a short-lived device code/QR flow. The person
   can recognize which two endpoints are being linked. Codes expire and cannot
   be reused; established links survive ordinary application restarts. Remote
   traffic is authenticated and encrypted. Local access can use an OS-protected
   channel. Routine use of an established link does not require repeated pairing.

4. **The selected target stays the selected target.** Devices have stable identities
   and recognizable names. Reach exposes the sessions and surfaces needed to
   select an existing personal session or a separate environment. A changed device
   identity cannot silently inherit an established link. Window, profile and
   action binding follow [Control and scripting](control-and-scripting.md).

5. **Availability is factual.** Callers can distinguish an unreachable device,
   rejected link, missing OS permission, unavailable session and unsupported
   operation. Connection success does not imply every input method works. The
   response identifies the affected capability and next step in plain language,
   without making a person look up session IDs.

6. **Links can be inspected and revoked.** The person can see linked endpoints,
   remove a link, and prevent further requests through it, including an existing
   connection. Revocation does not claim to undo completed actions. Re-pairing is
   deliberate. Secrets and pairing codes do not appear in ordinary diagnostics.

7. **Reconnection preserves the task's meaning.** An interruption can reconnect to
   the same device and identify the existing work. It does not select another
   desktop, duplicate a task or erase control state. Target contention, interrupted
   effects, automatic retry and explicit Stop/Resume have one authoritative home:
   [Coexistence and recovery](coexistence-and-recovery.md).

8. **Finish the connection from the actual caller.** For a supported agent host,
   setup verifies that its tools are discoverable and callable, and that an
   operation reaches the selected target. A running companion or installed
   package alone is insufficient. The ordinary API remains available for other
   callers; a host that cannot expose tools is reported as an integration gap,
   not disguised as a device permission request.

Access does not depend on which agent created a resource. Handoff and cleanup
follow [Coexistence and recovery](coexistence-and-recovery.md).

## Boundaries and flexibility

Reach does not require a Reach cloud account, relay service or subscription for
direct connections. A future relay may make otherwise unreachable devices easier
to reach, but would be a separate, explicit connection option. The initial
contract does not promise arbitrary NAT traversal or silently install a VPN,
change firewall rules or expose a device to the public internet.

Transport, native authentication adapters, discovery and pairing screens remain
implementation choices. Model configuration belongs in
[Intelligence and decisions](intelligence-and-decisions.md).

## How to recognize a working result

Exercise local use, LAN use, a configured remote route, and container-to-parent
use. Pair once, restart both endpoints, reconnect and use the same selected
target. Then revoke the link and verify an already-connected caller cannot issue
new work. Test an offline device, a replaced identity, a closed window and a
missing permission; each must explain the actual failure without affecting a
different target. Verify that another linked caller can clean up a selected
resource without creator-only checks.
