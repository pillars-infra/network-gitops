# Independent deployment acceptance stages

All stages use customer-owned cluster identities, configuration and private
artifact storage. Neither installation nor continued operation may require a
service-backend deployment or RE8CH control endpoint. A successful stage is
limited to its named components, versions, topology and probes.

| Stage | Environment | Required acceptance |
| --- | --- | --- |
| 1 | One independent server, one single-node cluster | Clean bootstrap; real network Chart installation; Pod/Service DNS and HTTP; ingress and egress; deny/allow policy; immutable replay; configuration update and restoration; operation with RE8CH dependencies blocked; restart recovery. |
| 2 | Two independent servers in one cluster | Cross-node Pod and Service traffic; DNS and policy across nodes; remote endpoints and MTU; workload rescheduling and node return; real consumer continuity and explicit expected interruptions. |
| 3 | Two independently administered clusters | Independent installation on both targets; authenticated cross-cluster service; separate identities and permissions; disconnect and reconnect; each cluster's local services continue without the other cluster or RE8CH control services. |

Stage 2 is not control-plane HA certification. An embedded-etcd HA deployment
needs a separate three-or-more-server topology and quorum-failure tests.
Multiple VMs on one physical host do not qualify independent host failure.

## Stage 1 baseline

Start from a clean Linux server, inventory existing services and preserve SSH
and host firewall access. Use a pinned single-node K3s build with its bundled
Flannel and network-policy controller disabled, so the network Chart supplies
the actual data plane. Disable unrelated bundled services to fit a small test
host. Keep the Kubernetes API restricted to the customer and local workload
paths; do not expose an administrator credential publicly.

The first product profile is the repository's digest-pinned Cilium Chart with
single-node, cluster-pool IPAM, tunneling and one operator. Hubble, Envoy,
Gateway API, BGP and cross-cluster features are outside this baseline. Their
absence must not be reported as successful qualification. Use a separate
small Chart to exercise DNS, HTTP, NodePort and policy with real consumers.

Collect a private preflight snapshot, source/chart/image digests, accepted
plans, per-operation receipts and consumer-probe results. Publish only coarse
claims and references. Hostnames, addresses, kubeconfig, passwords, identities,
raw output and exact runtime timelines stay in private evidence.

Acceptance checklist:

1. The host is inventoried and the selected versions and resource limits are
   recorded. CPU or memory below the supported recommendation is a stated
   limitation, not a capacity or performance result.
2. Bootstrap the cluster and install the real network Chart through the
   standalone customer adapter. Cilium and its operator become Ready; the
   node and CoreDNS become Ready.
3. From an actual test Pod, resolve Service DNS, call the Service and reach a
   non-RE8CH Internet endpoint. From outside the cluster, call the test ingress
   endpoint. A NodePort probe qualifies NodePort only, not Gateway API or a
   public-DNS/TLS product.
4. Apply deny then allow network-policy settings and verify both responses
   from the consumer. Clear the policy and verify recovery.
5. Replay the accepted immutable plan, update the declared HTTP response,
   restore the previous plan, and verify stable resource identities and real
   responses throughout the supported operations.
6. Deny the known RE8CH control/service destinations for host and workload
   traffic. Verify the denial itself, then repeat immutable delivery and
   functional probes while the restriction is active. The customer package
   contains no RE8CH credentials or cluster-specific production bindings.
7. Restart the cluster service and observe recovery of the network components,
   node, DNS and external consumer response. Record any interruption.
8. Wrong target, changed digest, unapproved bootstrap and foreign ownership
   reject without taking over another writer's resources.

Keep the qualified customer installation available after acceptance, remove
temporary denial policies and probes that would surprise later use, and keep
the receipts in the customer's private storage. Do not uninstall or reboot a
server hosting pre-existing services without an explicit migration plan.

## Later-stage gates

Stage 2 begins only after a second server is explicitly assigned and Stage 1
has evidence. Record the CNI transport, routing mode, ports and MTU before
joining the node. Node failure tests must distinguish data-plane resilience
from loss of a single control plane.

Stage 3 requires two independently authorized targets and an explicit service
export/import contract. AmongCluster or another selected product must bootstrap
its own required identity and trust material without the RE8CH backend. Test
local function, remote function and control reachability separately. A Ready
connection alone is not functional acceptance.

## Current qualification

The Stage 1 Cilium baseline passed on an independent Ubuntu single-node host
using K3s v1.36.4+k3s1, Helm v4.2.3 and the profile's locked Chart/images. Pod
and Service DNS/HTTP, external NodePort requests, Internet egress, deny/selective
allow/open policy, immutable replay, configuration update/restoration and
negative authorization cases passed with real consumers.

Host and Pod access to the selected RE8CH control/service destinations was
reachable before isolation and denied afterward. Chart replay and functional
probes passed during that restriction. K3s restarted under isolation; all 25
sampled external HTTP requests succeeded, and network components, DNS and node
readiness recovered. This is a bounded observation, not an availability SLA or
a host-reboot test. The temporary isolation was removed and both host and Pod
reachability were checked again.

Local Chrome verified the baseline response, updated response and restored
response with no captured console errors. Fresh installation under isolation
also passed after fixing numeric resource quantities and bounded same-UID
resourceVersion refresh. Initial failures and the corrected test isolation
fixture remain in private evidence.

The host has one CPU and 2 GB RAM, below the K3s server CPU minimum. These
results qualify this small functional baseline only; they do not establish a
supported capacity or performance envelope. Public authoritative DNS/TLS,
Gateway API, PublicEdge, Advanced Fabric, AmongCluster and multi-node/cluster
behavior are not qualified by Stage 1. At that baseline checkpoint, Stages 2 and 3 had not run. See the later Stage 3 qualification below.

## Extended single-node capability acceptance

The baseline does not cap Stage 1 at Cilium. Qualify independent modules using
native Helm when their CRDs or hooks require it, with the customer's own
certificates, DNS delegation, path configuration and artifact storage.

- PublicEdge: public UDP/TCP authority and out-of-zone refusal; a delegated test
  hostname with trusted HTTPS; actual transport observations for a customer
  ingress; backend failure, edge disable and recovery. Preserve the distinction
  between transport readiness, service health and DNS selection. The test
  adapter qualifies a customer-managed ingress, not Gateway API auto-discovery.
- DNS: Service and external queries over UDP/TCP/DoH GET/POST, negative Service
  answers, invalid CA rejection, and operation after all CoreDNS Pods are gone.
  Restore CoreDNS afterward. Existing TLS Secret mode must render no
  cert-manager objects and DNS must work with the observation controller stopped.
- Egress: customer-owned file-provider Secret, real TLS through a selected path,
  private-network direct routing, path failure without silent direct fallback,
  and recovery. A restricted in-cluster CONNECT fixture proves selection and
  forwarding only; it cannot prove another WAN or region.
- Advanced Fabric: actual declared node inventory, nonempty live observations,
  observe-only enforcement, truthful unknown evidence, and no backend dependency.
  Unused collectors may be disabled explicitly; never label absent measurements
  healthy or claim multi-node/BGP/RouterOS/cross-cluster behavior from one host.

Repeat positive probes with verified host/Pod denial of the known platform
control destinations. Keep the initial failures and resource-pressure snapshots.
On a constrained host, record which modules ran simultaneously and which ran
sequentially; individual functional success does not establish whole-stack
stability or supported capacity.

The extended single-node evaluation has now exercised the real PublicEdge
runtime, customer-provided ingress TLS, independently enabled Advanced Fabric
DNS and Mihomo file-provider egress through the customer adapter. PublicEdge
service failure and disable/recovery, eight DNS checks (including DoH trust
rejection and operation with no CoreDNS Pods), selected-path failure/recovery
and private direct routing passed. Local Chrome verified the trusted delegated
hostname. Verified platform destination denial coexisted with positive DNS,
egress and authoritative-answer probes after the isolation fixture explicitly
preserved local-node traffic.

Advanced Fabric produced a fresh real-node snapshot and host route/tunnel
observations in observe-only mode; incomplete topology/measurement evidence
remained Partial. The observer phase ran separately from the complete egress
fixture. At that extended-stage checkpoint the constrained-host profile disabled
observation collectors and retained independent DNS, PublicEdge and egress.
The subsequent Stage 3 profile paused those earlier acceptance workloads to
fit the additional peering components; their configuration was retained. This is not a
simultaneous full-stack stability qualification: API timeouts, memory pressure,
operator lease loss and probe restarts occurred during combined operations and
remain in private evidence. The source chart changes are tracked separately in
advanced-fabrics/core#126; they are a candidate, not a published product release.


## Stage 3: independent customer service peering

Two independently bootstrapped single-node clusters have now passed the bounded
service-peering profile with distinct cluster identities and trust roots. A
customer-owned Hub runs on the larger host, and each cluster runs its own Agent
and Gateway. Local workload consumers exchanged real service requests over QUIC
mTLS. No service-backend or managed Kubernetes access was deployed.

Acceptance includes wrong-target plan refusal, wrong identity and untrusted or
missing client-certificate rejection, non-exported service refusal, temporary
transport cuts with local Service continuity, recovery, and verified host/Pod
isolation from known platform destinations. Application update and restoration
were observed in local Chrome. Service withdrawal and republication, sequential
Agent/Gateway restarts, unchanged identities and accepted native-plan replay
also passed. Private records retain initial failures and corrective work.

Stopping the customer Hub initially leaves the direct data path operational.
After dynamic export leases expire, new streams are rejected; restoration of
the Hub renews authorization and restores requests. This is a control-plane
dependency owned by the customer. Long-lived stream draining remains untested.

The smaller node's prior edge, independent DNS, egress and observer acceptance
workloads are paused for memory. Keep the larger host as the management profile
and the smaller host as a lightweight target for subsequent CLI tests, without
moving cluster-specific identity keys. PublicEdge runtime state is currently
cluster-local: hosting its control components on another cluster does not by
itself make remote discovery or configuration work.

Stage 2 remains unexecuted. Stage 3 qualifies neither multi-node HA nor
cross-cluster PodCIDR routing, BGP, host reboot, supported production capacity or
simultaneous operation of every product. Candidate deployment fixes remain in
[AmongClusters PR 113](https://github.com/among-clusters/among-clusters/pull/113).

## Maintenance evidence

Preserve the private accepted plans, source and artifact pins, initial failures,
consumer checks, restoration receipts, final running/paused inventory, and known
unverified behavior. Index each run by product, source revision, operation and
result. Installation acceptance and recurring CLI operation acceptance are
separate records; a successful Chart rollout cannot substitute for a real CLI
change and consumer readback. Keep credentials and identity private keys out of
archives. Raw topology and telemetry remain restricted; Git holds reusable
procedures and sanitized claims only.
