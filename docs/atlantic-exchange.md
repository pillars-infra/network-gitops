# Re8ch and Atlantic exchange contract

Re8ch is the home cluster (H). Atlantic owns its services and their local
startup and recovery. This contract defines the intended paths. See
[#623](https://github.com/pillars-infra/network-gitops/issues/623) for deployment
evidence and [#405](https://github.com/pillars-infra/network-gitops/issues/405)
for removal gates. A service announcement does not authorize a route.

## Traffic classes

| Consumer → owner | Data and protocol | Target path |
| --- | --- | --- |
| H → Atlantic | WebMail UI and application requests | Public HTTPS on `mail.re8ch.com` to Atlantic WebMail |
| H → Atlantic | JMAP, mailbox data and Stalwart HTTP endpoints | Public HTTPS on `id.re8ch.com` to Atlantic Stalwart |
| Atlantic WebMail and browsers → identity provider | OAuth discovery, login redirects, codes and tokens | Public HTTPS. Track issuer ownership separately from the Stalwart endpoint under [#381](https://github.com/pillars-infra/network-gitops/issues/381). |
| Mail clients → Atlantic | SMTP submission and mailbox retrieval | Atlantic public mail listeners with TLS and protocol authentication |
| H → Atlantic | Administration and other mail aliases | Explicit authenticated public endpoints owned by Atlantic. Do not publish a raw management listener. |
| Atlantic → H | Fabric packet metadata, drop and loss notifications | HTTPS POST to `pillars.service.re8ch.com/ingest/atlantic/v1/logs` using the Atlantic-only writer. No read or general proxy access. |
| Either direction | Proxy user traffic, Internet egress, public TLS and application payloads | Owner's published authenticated endpoint. Proxy configuration and actual proxy traffic are distinct. |
| Both network agents ↔ network control service | Peer identity and trust updates, approved service advertisements and withdrawals, policy versions, session health and acknowledgements | Explicitly authorized Among private services after bootstrap |
| Authorized installer → its own cluster | Kubernetes objects, preflight, rollout and readback | Direct cluster API with the target CA, audience and scoped identity. Never an Among service. |

## Private protocol

Use the existing Among signed control messages and authenticated QUIC peer
session. A private service can traverse a public underlay. Classify it by the
authenticated service contract, not by the IP range. Record the underlay
separately when a physically private route is required.

- Bind each direction to a source peer, destination peer, service identity,
  protocol and allowed operation. Deny unlisted exchanges. Never export a
  generic tunnel, Kubernetes API, unrestricted SOCKS proxy or arbitrary URL.
- Validate the expected SPIFFE peer, confirmed trust bundle, message signature,
  audience, expiry, generation and nonce. Reject replay, stale policy and
  cross-customer identities. Keep private keys and workload credentials local.
- Exchange service identifiers, endpoints, protocol, policy reference, lifetime
  and status only as required by the approved service. Expire or withdraw
  stale reachability. Preserve locally accepted configuration during a partition.
  Each cluster applies its own approved intent.
- Bootstrap trust and candidate discovery must work before the private link
  exists. Keep explicit authenticated rendezvous separate from steady-state
  control. The current HTTPS Hub and Broker URLs do not prove private delivery.
  Do not move privileged credential issuance into a generic peer channel.
- Keep bulk telemetry, raw packet data, application content and user tokens
  outside the private control protocol. A private link failure must not reroute
  these flows or silently redirect control messages to an unapproved endpoint.

## Transition gates

1. Inventory static imports, exports, dynamic export files, advertised Services,
   HTTPRoutes, EndpointSlices, ExternalNames and actual callers on both sides.
   Compare synchronized gateway logs with application requests. Separate probes
   from users and distinguish WebMail, Stalwart management and the IDP service.
2. Move each caller to its verified public endpoint before retiring the private
   binding. Exercise a fresh login, attachment, mail submission and retrieval,
   and authenticated proxy TCP and UDP where applicable. Preserve existing
   aliases until their consumers have moved. Track egress under
   [#414](https://github.com/pillars-infra/network-gitops/issues/414).
3. Replace legacy Kubernetes imports with independent direct delivery and
   object-specific authorization checks. Remove both static and dynamically
   generated Kubernetes advertisements. Never use an old import for testing.
4. Require peer identity, transport and signed round-trip evidence in both
   directions. Test wrong peers, replay, expiry and revoked policy. Require a
   real consumer receipt for each allowed operation. A heartbeat, active grant
   or open socket alone cannot establish success.
5. Verify public operations during an approved private-link interruption and
   verify local recovery without the other cluster. Confirm no residual business
   streams or automatic republishing before completing the cutover.
