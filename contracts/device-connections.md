# Connections

For people adding devices and callers controlling them. A connected caller can
select the intended device and make a real operation without internal IDs or
repeated setup rituals.

- A small model-free helper provides native access. Its setup guides required OS
  permissions and verifies actual capture/input, not merely a running process.
- Local use and directly reachable LAN, Tailscale or other configured routes share
  an interface. Discovery is optional; a saved address works. Reach does not
  require a cloud account or install a VPN to make a direct connection.
- Pair using native authentication or an expiring, single-use code/QR flow. The
  person can recognize the endpoints. Remote traffic is authenticated and
  encrypted; saved identity persists across address changes and normal restarts.
- Devices have recognizable names and stable identities. Replaced identities do
  not inherit a link silently. Selection within a device follows [Control](control-and-scripting.md).
- Expose concrete failures: unreachable endpoint, revoked link, missing OS grant,
  unavailable session or unsupported action. Explain the useful next step.
- Links can be listed and revoked, including on an existing connection. Credentials
  stay out of ordinary diagnostics. Revocation does not undo completed effects.
- Stdio and authenticated HTTP MCP expose the same ordinary operations. A caller
  adapter fixes its saved device selection and preserves that link's TLS identity.
  Protocol initialization or reconnection never grants access or clears Stop.
- Setup for a supported agent host ends with discoverable, callable tools and a
  successful operation from that host. Installing a helper alone is insufficient.
  Unsupported host integration is reported as such, not as missing user approval.

Reconnect and management by another caller follow [Coexistence](coexistence-and-recovery.md).
Transport libraries, discovery and screens may change while preserving identity
and these behaviors. A hosted relay is a later optional connection route.

**Check:** pair once, restart, reconnect, operate, then revoke an active caller.
Try a changed identity and unavailable target. Confirm no action lands elsewhere.
