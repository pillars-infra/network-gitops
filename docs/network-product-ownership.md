# Pillars network product ownership

The network products share the `pillars-infra` GitHub organization while keeping
independent repositories and release lifecycles:

- [Network GitOps](https://github.com/pillars-infra/network-gitops): customer
  delivery framework and the RE8CH integration with its existing protected writer.
- [AmongClusters](https://github.com/pillars-infra/among-clusters): authenticated
  service peering, owner Hub, Agent and Gateway.
- [Advanced Fabrics](https://github.com/pillars-infra/advanced-fabrics-core):
  network observation, assessment and independently configured DNS components.
- [PublicEdge Manager](https://github.com/pillars-infra/public-edge-manager):
  authoritative edge selection and daily edge operations.
- [Mihomos Cluster](https://github.com/pillars-infra/mihomos-cluster): configured
  outbound paths and their runtime integration.

Repository transfers preserve repository identity, Git history, pull requests,
releases and visibility. Old repository URLs redirect to the new location. Do
not recreate a repository at an old location, because doing so removes its
redirect. Organization-scoped container and Helm OCI artifacts do not move with
Git history. Keep published, digest-pinned artifacts readable at their original
registry locations; future publication must explicitly target the new owner.
Do not rename API groups, Go modules, SPIFFE identity domains, existing Secrets
or installed releases merely because the repository owner changed.

Source-organization package namespaces remain for backward compatibility.
GitHub Pages URLs without custom domains change after a repository transfer;
use the new Pages location rather than assuming a repository redirect also
redirects a website. Existing custom-domain configurations must be read back.

## Installation and daily operations

A customer installs the base profile with its own explicit cluster connection,
reviewed artifact digests, configuration and existing Secret references. The
framework must not require service-backend for installation or operation.
A customer-owned control component, such as the AmongClusters Hub, is still an
explicit runtime dependency of the profile that selects it.

Repeated operational changes belong to product CLIs with an explicit target,
preview, bounded mutation, readback and restoration. A Chart rollout receipt
qualifies delivery only. Preserve CLI functional probes separately, including
failed changes and rejected stale or incorrect target identities. Read-only
observation CLI commands do not establish support for route mutation.

Candidate daily-operation entries are documented in
[AmongClusters](https://github.com/pillars-infra/among-clusters/pull/114),
[Advanced Fabrics](https://github.com/pillars-infra/advanced-fabrics-core/pull/127)
and each product's CLI documentation. The customer package is tracked in
[PR 442](https://github.com/pillars-infra/network-gitops/pull/442); packaging an
installer and selected CLI scripts does not bundle a Kubernetes distribution,
all host tools, Python dependencies or container images.

For a small evaluation layout, place management components on the larger host
and retain the smaller independent cluster as a lightweight test target.
Independent clusters retain independent Kubernetes control planes and identity
keys. A component that reads only cluster-local runtime state does not gain
remote-cluster management simply by moving to a larger host.

Keep private maintenance evidence in a restricted, checksum-verified archive
with an indexed source revision, pinned artifacts, accepted plans, failed and
successful operations, consumer probes, restoration receipts and final state.
Public Git contains reusable procedures and sanitized claims, never raw private
endpoints, identities, topology, credentials or operational telemetry.
