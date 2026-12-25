# RE8CH recipe rollouts

Newest first. Add an entry whenever the active recipe changes. Always start from the recipe that the active `customer-config.json` points to, and compare its SHA with the latest entry. A script that pins an older baseline must be prepared again.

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
