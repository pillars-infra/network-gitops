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
RE8CH is a Pillars customer and runs the same independent product.

<!-- gitops-status:start -->
[![Reconcile](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml?query=branch%3Amain)
[![Contract validation](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml?query=branch%3Amain)

A badge reports its latest workflow, not whole-domain health. Inspect the run's
declared scope, accepted digest, SSA result and separate runtime observation.
<!-- gitops-status:end -->

## Customer deployments · 客戶部署

| Customer · 客戶 | Delivery status · 部署狀態 | Live usage · 使用情況 |
| --- | --- | --- |
| RE8CH | [![RE8CH deployment](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch.json)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml?query=branch%3Amain) | [![re8ch usage](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-usage.json)](customers/USAGE.md) |
| Atlantic | [![Atlantic deployment](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic.json)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml?query=branch%3Amain) | [![atlantic usage](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-usage.json)](customers/USAGE.md) |

Customers are declared once in [`customers/customers.json`](customers/customers.json).
On every delivery run (and every 6 hours) the Pages workflow derives a coarse
state from the customer's delivery workflow on `main` and publishes a
[shields.io endpoint](https://pillars-infra.github.io/network-gitops/customer-status/index.json):

- `delivered`: the latest run passed completely.
- `delivered · degraded`: every reconcile job passed, but a gate such as
  acceptance-state selection failed.
- `failing`: a delivery job failed. `stale`: no completed run in 36 hours.
- `manual delivery`: the scheduled replay excludes this customer's releases.

Usage badges are synced at each delivery: after a reconcile or release, the
`customer-usage` workflow reads `/version` and the node list with the
customer's existing delivery identity (opt-in, read-only grant) and publishes
only a coarse summary (revision, Kubernetes minor, distribution, node bucket).
Nothing runs in the customer cluster. See
[customers/USAGE.md](customers/USAGE.md) for exactly what is reported.

客戶清單只在 `customers/customers.json` 維護一次;此處與
[組織首頁](https://github.com/pillars-infra) 的 badge 讀取同一份公開狀態,
只公開粗粒度狀態與 run 連結,不公開時間戳、拓撲或身份對應。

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

- [Cloud-bound delivery](docs/cloud-bound-target-delivery.md)
- [PodCIDR ownership](docs/podcidr-owned-prefix-reconciliation.md)
- [PublicEdge authority admission](operations/publicedge-authority-admission.md)
- [GeoIP contract](operations/geoip/README.md)
- [Cross-organization context](docs/CROSS-ORGANIZATION-CONTEXT.md)
- [Dynamic tools](docs/RE8CH-TOOLS.md)
