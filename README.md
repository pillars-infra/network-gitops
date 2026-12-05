# Pillars Network

[Open the product installation center](https://pillars-infra.github.io/network-gitops/#start) · [Configuration example](https://pillars-infra.github.io/network-gitops/#configure) · [Tools and OpenAPI contracts](https://pillars-infra.github.io/network-gitops/#components)

Install independently with your own cluster identity and pinned artifacts. The
[verified candidate instructions](https://github.com/pillars-infra/network-gitops/releases/download/installer-v0.1.0-candidate.1/INSTALL.txt)
provide the release-specific, checksum-verified Linux installation command.
The product site also provides a verified native local-console launcher and a
non-secret configuration example. Kubeconfig, SSH keys and private enrollment
files stay on your own machine. The static site never manages a cluster directly.

Daily clients and API artifacts remain in their owning repositories:
[edgectl / PublicEdge](https://github.com/pillars-infra/public-edge-manager/releases),
[fabricctl / Advanced Fabric](https://github.com/pillars-infra/advanced-fabrics-core/releases),
and [among / Among Clusters](https://github.com/pillars-infra/among-clusters/releases).
RE8CH integrates with the same independent product.

<!-- gitops-status:start -->
[![Reconcile](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml?query=branch%3Amain)
[![Contract validation](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml?query=branch%3Amain)

A badge reports its latest workflow, not whole-domain health. Inspect the run's
declared scope, accepted digest, SSA result and separate runtime observation.
<!-- gitops-status:end -->

Alongside the standalone product entry point, this repository is the public
intent authority for the RE8CH network integration. Component product source
and release assets remain in their owning repositories.

## RE8CH integration authority

These production integration rules do not require standalone customers to deploy RE8CH.

- `clusters/re8ch` is the production root.
- GitHub Actions and the bounded cloud SSA executor are the only delivery path.
- Public Git contains schemas, abstract intent and encrypted bindings. Exact
  topology, endpoints, identity mappings and raw runtime evidence remain private.

## RE8CH production delivery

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
