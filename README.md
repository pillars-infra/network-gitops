# Pillars Network

**English** · [中文](README.zh.md)

[Open the product installation center](https://pillars-infra.github.io/network-gitops/#start) · [Configuration example](https://pillars-infra.github.io/network-gitops/#configure) · [Tools and OpenAPI contracts](https://pillars-infra.github.io/network-gitops/#components)

Install independently with your own cluster identity and pinned artifacts. The
[verified candidate instructions](https://github.com/pillars-infra/network-gitops/releases/download/installer-v0.1.0-candidate.6/INSTALL.txt)
provide the release-specific, checksum-verified Linux installation command.
The product site also provides a verified native local-console launcher and a
non-secret configuration example. Kubeconfig, SSH keys and private enrollment
files stay on your own machine. The static site never manages a cluster directly.

Daily clients and API artifacts remain in their owning repositories:
[edgectl / PublicEdge](https://github.com/pillars-infra/public-edge-manager/releases),
[fabricctl / Advanced Fabric](https://github.com/pillars-infra/advanced-fabrics-core/releases),
and [among / Among Clusters](https://github.com/pillars-infra/among-clusters/releases).
RE8CH is a Pillars customer and runs the same independent product.

<!-- gitops-status:start -->
[![Reconcile](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml?query=branch%3Amain)
[![Contract validation](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml?query=branch%3Amain)

A badge reports its latest workflow, not whole-domain health. Inspect the run's
declared scope, accepted digest, SSA result and separate runtime observation.
<!-- gitops-status:end -->

## Customer deployments

| Customer | Last successful native apply | Usage |
| --- | --- | --- |
| RE8CH | [![RE8CH native receipt](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-native.json)](https://pillars-infra.github.io/network-gitops/#customers) | [![RE8CH usage](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-usage.json)](customers/USAGE.md) |
| Atlantic | [![Atlantic native receipt](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-native.json)](https://pillars-infra.github.io/network-gitops/#customers) | [![Atlantic usage](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-usage.json)](customers/USAGE.md) |

<details>
<summary>Migration history</summary>

| Customer | Legacy delivery |
| --- | --- |
| RE8CH | [![RE8CH legacy delivery](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-delivery.json)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml) |
| Atlantic | [![Atlantic legacy delivery](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-delivery.json)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml) |

</details>

The native column records the last successful apply. Later attempts and current workload health are not inferred from that success.

Atlantic has independently verified PublicEdge authoritative DNS, its native
management API and UDP transit, including CLI configuration and preservation
across native reconcile. This scoped acceptance does not establish dynamic
health-based DNS selection, shared-domain authorization or Fabric installation.

Customers are declared in [`customers/customers.json`](customers/customers.json).
A dedicated opt-in read identity observes the actual native installation
record and summarizes node/version facts in memory. The native receipt carries
the compiled release/source version and its original successful reconcile hour;
a collector run cannot refresh an old success. A workflow revision never stands
in for the installed version. No reporting agent or vendor GitHub token runs in
the customer's cluster, and RE8CH service-backend is not required.

Native badges distinguish recent applied delivery, stale, not reporting and
reporting off. They do not imply workload readiness, traffic acceptance or all
component versions upgraded. Legacy Actions outcomes remain visible separately,
including `failing` and `manual delivery`; they do not define native installation
state. [The Pages customer table](https://pillars-infra.github.io/network-gitops/#customers)
and organization profile use the same validated public declarations.

Only the [declared coarse summary](customers/USAGE.md) becomes public. Raw
records, recipes, exact resource counts, topology, identity bindings and precise
event times remain private. Missing or invalid evidence never becomes success.

Alongside the standalone product entry point, this repository holds the public
intent for the RE8CH customer deployment. Component product source
and release assets remain in their owning repositories.

## RE8CH customer deployment

These rules apply to the RE8CH customer environment. Other customers do not need RE8CH.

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

- [Customer-owned installation and RE8CH adapter boundary](docs/customer-installation.md)
- [Three-stage independent deployment acceptance](docs/customer-test-stages.md)
- [Cloud-bound delivery](docs/cloud-bound-target-delivery.md)
- [PodCIDR ownership](docs/podcidr-owned-prefix-reconciliation.md)
- [PublicEdge authority admission](operations/publicedge-authority-admission.md)
- [GeoIP contract](operations/geoip/README.md)
- [Cross-organization context](docs/CROSS-ORGANIZATION-CONTEXT.md)
- [Dynamic tools](docs/RE8CH-TOOLS.md)
