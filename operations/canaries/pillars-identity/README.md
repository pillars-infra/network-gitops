# Pillars identity ingress candidate

This offline candidate has no release or Kustomization reference. The target is
the Re8ch customer cluster, Gateway kube-system/re8ch-gateway-canary.
The listener is a single list element to be reviewed by the Gateway owner.
Never replace the existing listeners with this fragment.

1. Confirm the installation, namespace owner and independently issued product
   identity. Require the authenticated application to serve only its assigned
   database and issuer. Verify the Service port, ready EndpointSlices, in-cluster
   health and exact callback URL before routing.
2. Confirm zone control for db-rw.pilrs.org. A PublicEdge child delegation
   requires verification of parent NS, UDP/TCP SOA and authorization. The
   candidate uses existing ClusterIssuer re8ch-service-dns01 with DNS-01
   [CNAME following](https://cert-manager.io/docs/configuration/acme/dns01/).
   Its current wildcard certificate proves another hostname only. No DNS
   record or permission is included here. Before requesting issuance, both
   owners must approve challenge delegation, including the ability to prove
   control for a wildcard under the same name. The proposed **DNS-only**
   CNAME is _acme-challenge.db-rw.pilrs.org. pointing to the distinct
   _acme-challenge-pilrs-db-rw.re8ch.com. Validate the target authority,
   existing records, CAA and solver TXT access. If either owner declines,
   do not use this candidate. Keep delegation for renewal only while authorized.
3. Verify the certificate SAN, TLS chain, listener and cross-namespace
   selector. Use existing Cloud SSA delivery with independently reviewed owners.
4. Test all six routes before publishing the user-facing DNS address. Verify
   the Re8ch OAuth callback reaches /callback with query parameters intact,
   the product issuer is https://db-rw.pilrs.org/auth/v1, public keys are
   product-specific, and wrong audiences, /health, /admin and unlisted methods
   cannot reach the Service. Verify that no other route or default listener
   captures this hostname. The external probe can use the public JWKS URL
   after verifying a valid product key set. Test browser CORS separately if
   the client uses another origin. Do not introduce wildcard CORS.
5. On failure, stop onboarding, revert only the new traffic record, let prior
   TTLs expire, and roll back the exact listener, route and certificate changes.
   Retain data, other zone delegations and existing Re8ch endpoints.

Run `python3 verify.py` for local checks and `python3 verify.py r640-k3s-ssh`
to additionally read the issuer and installed CRD schemas. Neither invokes admission or
validates live connectivity, DNS ownership, controller acceptance or credentials.
