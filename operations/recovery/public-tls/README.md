# Host TLS passthrough

`haproxy.cfg.in` supplies the loopback receiver for the existing outer-SNI
DNAT contract. The existing host HAProxy owns this receiver. Cilium Gateway
continues to terminate TLS and own application routing; AmongCluster service
exports and public-edge DNS selection retain their existing owners.

Resolve `@GATEWAY_ADDRESS@` from the authenticated, digest-bound R640 public
authority inventory. Keep the rendered configuration and runtime observations
in private operator custody. Never substitute a node service identity or a
fallback address for the declared Gateway VIP.

For an explicitly authorized host recovery, first verify that the loopback
port and `/etc/haproxy/re8ch-public-tls.cfg` are unowned. Validate the rendered
fragment together with the complete existing `/etc/haproxy/` configuration
using `haproxy -c`, then install the fragment and gracefully reload the existing
HAProxy service. Preserve every existing API and database listener. If reload
fails, remove only the newly installed fragment and reload the prior directory.

Acceptance requires a trusted TLS connection through loopback, the declared
public origin, and the actual DNS-selected edge, followed by authentication
API, OAuth callback and browser-session checks. A TCP check or frontend page
response alone does not establish login availability. Verify existing API and
database listener health after reload. Later removal must be coordinated with
the outer-SNI forwarding owner so no forwarding rule targets an empty port.
