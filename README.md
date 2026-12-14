# Pillars Network

**English** · [简体中文](README.zh.md)

Manage ingress and DNS with PublicEdge, connect services across clusters with Among, and inspect nodes and traffic with Advanced Fabric.

[Open installation center](https://pillars-infra.github.io/network-gitops/) · [Example configuration](site/management.example.json) · [Delivery and status](docs/delivery.md)

Run the installer in your environment. Use the product APIs for daily operations. Scheduled checks only observe state. Installation and upgrades require a selected version and customer authorization.

[Releases and attestations](https://github.com/pillars-infra/network-gitops/releases) · [Wiki](https://github.com/pillars-infra/network-gitops/wiki) · [Discussions](https://github.com/pillars-infra/network-gitops/discussions)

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

The native column records the last successful apply. It does not show later attempts or current workload health. Only the [declared coarse usage summary](customers/USAGE.md) is public. Customers are declared in [`customers/customers.json`](customers/customers.json).

<!-- gitops-status:start -->
[![Reconcile](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml?query=branch%3Amain)
[![Contract validation](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml?query=branch%3Amain)

A badge reports its latest workflow, not whole-domain health. Inspect the run's
declared scope, accepted digest, SSA result and separate runtime observation.
<!-- gitops-status:end -->
