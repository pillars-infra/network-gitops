# RE8CH Network GitOps

<!-- gitops-status:start -->
[![Reconcile](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml?query=branch%3Amain)
[![Contract validation](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml?query=branch%3Amain)

A badge reports its latest workflow, not whole-domain health. Inspect the run's
declared scope, accepted digest, SSA result and separate runtime observation.
<!-- gitops-status:end -->

This repository is the public intent authority for RE8CH Gateway, DNS, Cilium
and cross-cluster network configuration. Open-source product source remains in
its owning organization.

## Authority

- `clusters/re8ch` is the production root.
- GitHub Actions and the bounded cloud SSA executor are the only delivery path.
- Public Git contains schemas, abstract intent and encrypted bindings. Exact
  topology, endpoints, identity mappings and raw runtime evidence remain private.

## Delivery

Reviewed changes compile deterministic, signed artifacts. `publish` creates a
new artifact; `reconcile` verifies and replays an accepted digest without
rebuilding it. Missing objects, changed identities, concurrent updates,
undeclared inventory and unsupported target bindings fail closed.

Runtime contracts cannot write RBAC, bind, escalate or impersonate. Bootstrap,
CRDs, credentials, hooks and other protected objects remain separate platform
authorities. An SSA result proves delivery execution, not network reachability;
acceptance needs independent real-consumer probes recorded as private evidence
plus a sanitized public claim.

## Evidence and context

Public evidence follows the shared
[privacy contract](https://github.com/re8ch/service-backend/blob/main/contracts/public-evidence-privacy/README.md).
Only coarse signed claims and randomized commitments are public. Private
witnesses stay in the
[Networking GitOps Observations Project](https://github.com/orgs/pillars-infra/projects/1)
or an approved evidence system.

Current entry points:

- [Cloud-bound delivery](docs/cloud-bound-target-delivery.md)
- [PodCIDR ownership](docs/podcidr-owned-prefix-reconciliation.md)
- [PublicEdge authority admission](operations/publicedge-authority-admission.md)
- [GeoIP contract](operations/geoip/README.md)
- [Cross-organization context](docs/CROSS-ORGANIZATION-CONTEXT.md)
- [Dynamic tools](docs/RE8CH-TOOLS.md)

## License scope

The standalone Pillars-Infra installer is Apache-2.0 under
[`installer/LICENSE`](installer/LICENSE). This mixed GitOps repository does not
apply that grant to enterprise cluster configuration or upstream components.
See [LICENSE-SCOPE.md](LICENSE-SCOPE.md) for exact boundaries and upstream notices.
