# Connections

A person or agent can prepare a device, select the intended target and perform a
real operation from the actual calling host without repeated setup rituals.

- One model-free helper serves local, LAN, Tailscale and existing network routes.
  A saved address works without discovery, a cloud account or an installed VPN.
- Setup operations are reusable library capabilities. Thin CLI/UI/agent guidance
  can prepare local or remotely accessible hosts, register browser integration,
  guide OS grants and verify actual capture/input. Prefer zero-touch setup through
  available authorized access; browser/OS-owned confirmations remain explicit.
- Pair through native authentication or an expiring single-use code. Authenticate
  control even on loopback and through tunnels. Remote control uses TLS with
  verified device identity. A tunnel encrypts its segment, not every caller.
- Each connection is **observe-only**, **browser-only** or **full-computer**.
  Observe-only permits desktop/browser discovery and observation plus status
  reads, never input, file/process APIs, pairing escalation or link administration.
  It applies built-in sensitive-app/host filtering and private-tab refusal.
  Explicit observation denylists apply in all modes; full-computer/browser-only
  do not gain new built-in refusals. Existing connection and CLI defaults stay
  unchanged. Full includes browser,
  native desktop, files and programs. Browser-only exposes browser operations and
  cannot escalate through native fallback, general process/file APIs or link
  administration. It is an API scope, not an OS sandbox or harmless-web guarantee.
- Pairing fixes the initial permitted mode; a new caller cannot raise it during
  pairing. Existing trusted links migrate as full-computer. An existing link's
  access mode or display name may be updated in place (without re-pairing or
  rotating credentials) from the dashboard, a full-computer link, or local
  `connect` re-registration, taking effect immediately on subsequent calls. Any
  connected caller may inspect its own link (`links.self`); narrowing its own
  access or renaming itself (from browser-only/full-computer) is permitted, and
  when the device owner enables assistant self-service (`links.settings` or the
  dashboard toggle), any connected caller may also switch its own access mode
  in place. Device names/identities and normal pairings
  survive updates, restarts and a power loss. A helper whose saved state was
  damaged still starts: it makes its own local link again and says so when it had
  to replace its TLS identity. Replaced identity does not silently inherit a link.
- Applications inspect and quietly reuse the authenticated local installation
  through public setup operations. Reuse does not replace its identity, listeners,
  browser registration or grants. A separately revocable integration link preserves
  other links and pending pairings. Readiness separates connection, setup and an
  observed target; unknown native readiness is not usable native control.
- An assistant on the same computer connects itself with one command. It gets
  its own named, separately revocable link, whose credential goes only to a
  private file, and the guidance to make a first call from that installation and
  system. Asking again under the same name reuses the link. A person can hand any
  assistant a short message that names this installation's program.
- Starting the helper at sign-in is the user's choice, off until enabled and
  removable again. It reuses the installation's state, so the device identity and
  pairings are the same after a restart. Signing in and secure prompts remain the
  person's steps.
- A restart request is not a restart. Within a time limit the caller chooses,
  Amplifier Reach reports separately whether the helper answers, whether the device's boot
  identity changed and whether its desktop is ready. When the helper does not
  answer, Amplifier Reach reports that it cannot tell a device that is off from one waiting
  for sign-in or one without its helper; it never fills that gap with a guess.
- Authenticated configuration handoffs use expiring one-use navigation tickets,
  scoped to the originating link. Durable credentials never enter handoff URLs.
- List/revoke links without exposing secrets. Revocation affects existing callers
  but cannot undo completed effects. Report reachability, identity, missing grant,
  unavailable session and unsupported capability with a useful remedy. One
  diagnostic report names the program in use, other programs of its name on PATH,
  versions, state folder, connection and desktop readiness; every repair it
  suggests preserves pairings and settings. A helper that starts says that it
  runs and how to open its dashboard.
- Stdio and authenticated HTTP MCP use the same operations and connection scope.
  Initialization/reconnect is not permission escalation or a replay of old input.
  A supported managed host requires a successful tool call through that host.

The extension receives a browser-scoped connection, not an unrestricted helper
credential. Per-profile setup and identity follow [Control](control-and-scripting.md).
A hosted internet relay remains optional future work.

**Check:** fresh pairing and actual caller operation; reconnect/update; a power
cut seconds after the helper's first start; a restart that happened and a restart
request that did not take effect; the helper back after a restart and sign-in with
the same identity and link; wrong
identity and revoked token; browser-only rejection of every native escape; TLS and
authentication through a loopback tunnel; actionable setup failure and recovery.
