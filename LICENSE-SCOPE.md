# License scope

This is a mixed infrastructure repository. There is deliberately no blanket root
license grant for every file or deployment record.

| Material | License scope |
| --- | --- |
| Original Pillars-Infra installer code, embedded installer UI and release tooling under `installer/` | Apache License 2.0, as provided in [`installer/LICENSE`](installer/LICENSE). Existing third-party notices still apply. |
| The packaged upstream Cilium Helm chart under `charts/` | Its [upstream license](https://github.com/cilium/cilium/blob/main/LICENSE), included as `cilium/LICENSE` inside the chart archive. The bundled text is authoritative for that artifact. The installer license does not replace it. |
| Original software in the separate AmongClusters, Advanced Fabric and PublicEdge repositories | Their pinned [AmongClusters](https://github.com/pillars-infra/among-clusters/blob/api-v0.1.0-candidate.1/LICENSE), [Advanced Fabric](https://github.com/pillars-infra/advanced-fabrics-core/blob/api-v0.1.0-candidate.1/LICENSE), and [PublicEdge](https://github.com/pillars-infra/public-edge-manager/blob/api-v0.1.0-candidate.1/LICENSE) licenses and existing NOTICE files. This repository does not relicense them. |
| Third-party Go/Rust/npm dependencies, base images, data and copied upstream files | Their original licenses and notices. Component manifests and lock files identify versions, not ownership transfers. |
| `clusters/`, environment-specific policies, deployment records and delivery configuration | No new license grant is made here. Existing ownership, embedded notices and access restrictions remain in effect. These are not part of the standalone installer source distribution. |
| Other files without an explicit applicable license | No license is inferred from the installer subtree or from a GitHub badge. Review their existing provenance before redistributing them. |

The GeoIP maintenance documentation separately records upstream data attribution
and CC BY 4.0 obligations; see [`operations/geoip/README.md`](operations/geoip/README.md).
Do not replace upstream license text or remove notices while packaging a product.

The installer candidate workflow builds from the installer context and publishes
only its explicit product artifact allowlist. This scope notice does not publish
cluster delivery packages, grant rights over customer secrets/configuration, or
change any already published candidate tag or pinned component tuple.

GitHub's repository-level license detection may show no single license for this
mixed repository. That does not remove the explicit Apache grant for the
installer subtree, and displaying a root badge is not a reason to relicense
enterprise configuration.
