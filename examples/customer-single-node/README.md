# Single-node customer baseline

Use the three-stage acceptance procedure in `docs/customer-test-stages.md`.
`cilium.yaml` is a small, independently configured first-stage profile, not a
copy of the RE8CH production topology. It uses the existing vendored development
Chart and locked images; it is a qualification candidate, not a supported
production release or performance certification.

Export the profile into a private customer artifact directory with the matching
archive at `charts/cilium-1.21.0-dev.tgz`, relative to the exported `cilium.yaml`.
Use the pinned repository's `customer_install.py prepare`, review the private
plan, then execute `apply --bootstrap` with the customer's explicit connection.
Keep connection files, plans and raw evidence private.

The declared cluster must have no other CNI, the default K3s Pod CIDR, one Linux
node, native Kubernetes permissions for the reviewed Cilium inventory, and
access to its image registries. Configure the CNI binary/config paths from the
actual cluster runtime before preparing the plan. Do not adopt an existing
platform installation with this profile.

For functional acceptance, package `tests/fixtures/customer-chart` and set
`response`, `client: true`, a reviewed `nodePort`, and `policyMode: open`.
Exercise `policyMode: deny`, `allow-client`, then `open` through immutable
plans. The open plan restores traffic without requiring implicit pruning.
Functional probes must use the actual client Pod and an external consumer.
