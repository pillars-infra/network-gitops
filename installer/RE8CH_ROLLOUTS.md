# RE8CH recipe rollouts

Newest first. Add an entry whenever the active recipe changes. Always start from the recipe that the active `customer-config.json` points to, and compare its SHA with the latest entry. A script that pins an older baseline must be prepared again.

## 2026-12-31 20:54Z: take live events off a second metered node (#695)

- Active recipe: `node-relief-20261231/2-values`, `sha256:c62e7142dd9d4ca23f058846100981136d86c8c3ba91b795c7a394fcf5913721`
- Replaces: `gateway-operator-20261231/1-image`, `sha256:fd3407082b6aa8998eb758e6decf569b8cc45afc12e4cee95084741beb9d67f5`
- Policy step in between: `node-relief-20261231/1-policy`, `sha256:bbd8fcf880e82663c2e4dbbdbc078e5d00711aadb78d765ad5b6720a11ee0f96`

| Workload | Value | Before | After |
| --- | --- | --- | --- |
| `advanced-fabric-live-events` | hostname list, entry 5 | a metered cloud node | a duplicate of entry 0 |

**Why.** The node came back online and live events used most of its upload again. It now also runs the PublicEdge controller, so it should not run out of traffic.

**Checked.** Live events no longer runs on the node, and its upload fell from about 3.1 to 0.7 Mbps in short samples. The first scheduled replay on this recipe had not finished when this was written.

**Undo.** Run `drive.py rollback` from `node-relief-tools-20261231`. It only works while this entry is the active recipe. The value goes back, but the added `upgradePointers` entry stays.

## 2026-12-31 15:09Z: patched Cilium operator (#473)

- Active recipe: `gateway-operator-20261231/1-image`, `sha256:fd3407082b6aa8998eb758e6decf569b8cc45afc12e4cee95084741beb9d67f5`
- Replaces: `node-relief-20261225/2-values`, `sha256:6642f7e3fbebc615574dac6b1240a66714ad30ddf8cb171e84ec3ae51f04451e`

| Workload | Value | Before | After |
| --- | --- | --- | --- |
| `cilium-operator` | `containers/0/image` | `quay.io/cilium/operator-generic-ci:b790b432054017f157d678d9f6f1619ae0dc046c@sha256:5a003fb797d490c2f9557cbd0ef4129a7d6ef20cb803f66e668a4cd8d2a894fb` | `ghcr.io/pillars-infra/cilium-operator-generic@sha256:93d62e61407108c9d4a47d49d70b54eae19833b76288f5392e69190c17227ec0` |

**Why.** An operator that started while the API server was restarting could lose its Gateway controller and still look healthy. The [patched build](../delivery/cilium/operator/README.md) retries instead.

**Checked.** All three replicas run the new digest, and the leader loaded its Gateway controller. A temporary HTTPRoute was accepted at generation 1 and again at generation 2 after an edit, and served traffic both times. It has been deleted. The operator has not yet been through a real API server restart in this cluster.

**Keep in mind.** `ghcr.io` has no registry mirror here, and one node needed about 20 minutes to pull the 40 MB image. Pull a new digest on every operator node before installing it. The replicas roll one at a time, so the others keep working meanwhile.

**Undo.** Run `drive.py rollback` in `gateway-operator-20261231`, then `drive.py resume` to restart the reconcile timer. It only works while this entry is the active recipe.

## 2026-12-25 23:11Z: relieve offline and metered nodes (#678, #679)

- Active recipe: `node-relief-20261225/2-values`, `sha256:6642f7e3fbebc615574dac6b1240a66714ad30ddf8cb171e84ec3ae51f04451e`
- Replaces: `dns-sync-20261225/5-0823`, `sha256:4fc3af494d9a5bebe0cdbac2c6937be8e98f666262952db6986c609aeff0295f`

| Workload | Value | Before | After |
| --- | --- | --- | --- |
| `public-edge-manager-hidden-primary` | `tolerations/1/effect` | `NoSchedule` | `NoExecute` |
| `public-edge-manager-hidden-primary` | `tolerations/1/key` | `node.cilium.io/agent-not-ready` | `node.kubernetes.io/unreachable` |
| `advanced-fabric-live-events` | hostname list, entry 6 | a metered cloud node | a duplicate of entry 0 |

**Why.** The hidden primary is pinned to a node that is offline, and gained a stuck Pod every five minutes. Live events used most of the metered node's upload. The duplicate entry is deliberate, because the installer cannot shorten a list.

**Keep in mind.** The hidden primary still uses its earlier image. Move it to the current release once its node is back.

**Undo.** Run `drive.py rollback` from `node-relief-tools-20261225`, next to the recipe directory. It only works while this entry is the active recipe. The values go back, but the three added `upgradePointers` stay, because the installer cannot withdraw them.
