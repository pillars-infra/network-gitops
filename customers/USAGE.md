# Opt-in usage and native delivery declarations

Reporting is off by default. The native installer can complete installation and
reconcile with the customer's own identity, configuration and artifacts without
RE8CH, GitHub credentials or a reporting connection.

A completed native customer reconcile writes a small `runtimeReceipt` into its
existing private installation record, atomically with the successful recipe
commit. Its version is compiled from the released tag and source revision. It
reports **applied**, not workload readiness or consumer traffic. Failed delivery
and rejected CAS do not refresh the previous successful observation hour. A
ready installation record without this receipt does not prove fresh delivery.

For opted-in customers, the `customer-usage` workflow reads the exact record and
summarizes Kubernetes version and nodes in memory. It runs after delivery and
every six hours. This works equally for an independently installed customer:
Pillars does not need to own their reconcile timer or call service-backend.

| Public field | Example | Excluded |
| --- | --- | --- |
| `pillarsVersion` | `0.1.0-candidate.6+abcdef0` | CI HEAD substituted for installed version |
| `kubernetes.minor` | `1.33` | patch/build |
| `kubernetes.distribution` | `k3s` | node identifiers |
| `platform.provider` | `hcloud` | instance IDs/regions |
| `platform.architectures` | `["amd64"]` | node names |
| `scale.nodes` | `4-10` | exact count |
| `observedHour` | `2026-12-06T18:00Z` | minutes/seconds |
| native `outcome` / `verification` | `applied` / `not_inferred` | readiness or traffic inferred from apply |

Never published: IPs, names, namespaces, labels, resources, recipe bodies,
identity mappings, Secret values, logs, metrics, events or precise event times.
The collector binds an operator-configured installation record UID in memory
and rejects any field outside the public allowlist. Pages validates again.

## Enable independently

1. Configure a **dedicated read-only OIDC identity** for the reporting workflow.
   Do not reuse a delivery identity with resource-write or Secret access. The
   checked-in customer overlays describe the two opted-in customers' subject
   mappings; another customer chooses their own issuer/subject binding.
2. The customer admin applies `customers/access/overlays/<customer>`: only
   `list nodes`, `get /version` and `get` of the exact native installation
   ConfigMap. No list of ConfigMaps, other ConfigMaps, Pods, Secrets, writes or
   impersonation. The workflow tests these denials before collecting anything.
3. In that customer's reporting GitHub environment, configure encrypted environment secrets
   `CUSTOMER_KUBE_API_SERVER`, optional `CUSTOMER_KUBE_API_TLS_NAME`,
   `CUSTOMER_RECORD_UID` and `KUBE_API_CA_PEM`. All bindings/transport values
   are masked in public Actions logs; plain environment variables are not used. The transport
   verifies HTTPS with the supplied CA and uses short-lived GitHub OIDC tokens.
   No vendor GitHub token is placed in the customer's cluster.

Only coarse `runtime.json` and `report.json` are uploaded (seven-day retention).
The public renderer accepts artifacts solely from the main-branch reporting
workflow and rejects mismatched customer declarations. Raw API output stays in
memory and is never printed or written to the artifact.

## Opt-in public network view

Separate from usage: a customer that also wants to appear on the public
network map (cluster website) adds `network.sites` to its entry in
`customers.json` and applies the extra `customers/access/network` component in
its overlay. The `network` job of the `customer-usage` workflow runs hourly with the **same**
dedicated reporting identity.

The extra grant is `get` on the named Advanced Fabric conformance-probe result
ConfigMaps (`advanced-fabric-probe-<node>-host|pod` in `kube-system`, exact
`resourceNames`). It cannot list ConfigMaps or read any other object; the
workflow proves those denials, and that a metrics-store proxy is denied,
before collecting. Nodes join a declared site by their
`topology.kubernetes.io/region` label (already readable via `list nodes`), so
no node-to-site mapping is stored anywhere.

| Public field | Example | Excluded |
| --- | --- | --- |
| site `city`, `lat`, `lng` | `Shanghai`, `31`, `121` | addresses, providers, exact coordinates |
| site `nodes` | `1-3` | node names, exact count |
| site `role` | `gateway` | labels, namespaces |
| link hourly `p50Ms`, `p95Ms` | `34.2` | per-probe samples, node pairs, ports |
| link hourly `reachability` | `1.0` | probe targets, error kinds |
| customer | rendered as `Cluster 1` | customer name or id |

Per node pair the best-reaching probe plane (host or pod network) counts:
its success ratio is the pair's reachability and its p50/p95 the pair's
latency; a site pair takes the median over its node pairs. A site pair with
no successful probe in the hour has no latency and draws no arc, but still
counts in the overall reachability. Paths inside one
site, nodes in undeclared regions and probe results older than 30 minutes are
dropped. Pages re-validates every report, accumulates hours into a rolling
seven-day history, drops clusters whose report is older than three hours, and
publishes `customer-network/network.json`. To opt out of the network view only,
remove `network` from the customer entry and the
`pillars-network-report-reader` Role/RoleBinding.

## Status meaning and opting out

- **Native reconcile applied**: a recent successful native receipt. This does
  not establish all workloads ready, all component images latest or live traffic.
- **Legacy delivery**: the separate Actions replay outcome, including real old
  failures. It is retained as separate evidence and never substituted for the
  native receipt.
- **Usage**: the allowlisted platform summary with the actual native version.
- Missing reports remain **not reporting**; old native receipts become **stale**
  even when the collector runs again. A failed collector never invents new success.

Remove both `pillars-usage-reader` ClusterRole/ClusterRoleBinding and
`pillars-runtime-report-reader` Role/RoleBinding to opt out. Revoke the dedicated
OIDC binding as appropriate. Public freshness expires after the declared window;
artifacts expire after seven days. No reporting agent, new Secret, CronJob or
reporting egress runs in the customer cluster.

## Opt-in public flow events (Hubble)

Customers that also opt into flow events apply the `customers/access/flows`
component. It runs a CronJob in `kube-system` every 10 minutes that reads the
cluster's own hubble-relay and writes only a summary to
`kube-system/pillars-network-flows`: event time, request kind (by port or L7
type), source and destination node *region*, and for traffic from outside the
cluster the remote **/24 network and country** (db-ip lite) with direction
(`in` = the remote opened it, `out` = the cluster called out). Public HTTP
ingress is proxied by the gateway, so client addresses usually appear only as
L7, not here. Pods,
namespaces, node names and full IPs stay in the cluster. The reporting
identity can only `get` that one ConfigMap; the `flows` job of
`customer-usage` re-validates every field (`customers/flows_report.py`) and
Pages publishes a rolling 7-day `customer-network/flows.json`.

### Independent reporting permission handoff

When the customer already owns the sampler, render only
`kubectl kustomize customers/access/overlays/atlantic/flow-reader`
(or select the re8ch overlay). The complete overlay includes these same two
objects. Never install both as separate owners.

The customer operator must match the subject against the working runtime
reader and check the existing object UIDs and owner before planning. Add the
Role and RoleBinding through the customer's authorized installation recipe
only when both are absent. Stop for an explicit handoff if ownership differs.
Do not replace the runtime reader, bootstrap a writer or resume a retired
release. Verify with the dedicated customer-usage job. A passing authorization
check alone does not prove the summary exists or is fresh.

## Opt-in live packets (Hubble)

A customer that also applies the `customers/access/live-packets` component runs
one small Deployment that follows the cluster's own hubble-relay and sends a
batch every second to the public site (`pilrs.org/api/public/live/publish`).
Outbound HTTPS only; no port, hostname or stored secret is added to the cluster.
The pod signs in with a one-hour service account token that only this feed
accepts.

| Public field | Example | Excluded |
| --- | --- | --- |
| packets per route and second | `cn-hunan` to `cn-shanghai`, 42 | pods, namespaces, nodes, services |
| up to 60 packets a second with their time | `2026-12-25T00:00:00.123Z`, `https` | payload, full addresses, ports |
| internet side | country and /24 prefix, who opened it | the full remote address |

A packet is traced many times on its way, so each is counted once, where it
arrives: at the receiving pod, or at the receiving node's own interface. Internet
traffic is counted at the node's interface. Tunnels between the cluster's own
nodes are left out, because the packets inside them are already counted. Packets
to a node whose tunnel device Cilium does not attach to are not seen, and neither
is anything arriving at a node whose Cilium agent is down, so real numbers can be
higher. The counts are per packet only while Cilium's `monitor-aggregation` is
`none` (`customers/packet-observation/check.py`). A node whose Hubble
queue overflows skips events; the feed passes on how many (`lost`), and the page
then says the number is a minimum. Otherwise Cilium itself folds
packets together and the feed must not be labelled as packets.

Reading events costs the node upload (about 0.4 Mbps on a small cloud server).
Set `WATCH_NODES` to the nodes that can afford it. Packets to the others are then
counted where they leave, and the others' own internet traffic is not shown.

The component needs `customers/access/flows` for its collector module and
read-only topology grant. To opt out, delete the `pillars-live-packets`
Deployment; the site then shows the feed as disconnected.
