# Pillars independent installer candidate

This Rust installer delivers infrastructure into a customer-owned Kubernetes
cluster without service-backend or a RE8CH account. It embeds an offline local UI
and uses the Kubernetes HTTPS API directly. The same binary provides reviewed
installation, private connection/enrollment export and retained uninstall.

The supported existing-cluster profiles are:

- `management`: Cilium foundation, observe-only Advanced Fabric, initially idle
  PublicEdge, Among Hub/Agent/Gateway and the native product management APIs.
- `edge`: Cilium foundation plus the owner's enrolled Among Agent/Gateway/API.
  Enrollment carries a one-use invitation and public Hub CA, never the management
  CA private key or Hub administrator token.
- `outside-computers`: Cilium foundation plus the relay from
  [among-clusters](https://github.com/pillars-infra/among-clusters/blob/main/docs/edge-node.md).
  People share a service or a web page from their own computer, and visitors open an
  approved page with a personal link. It needs cert-manager with a DNS issuer, one
  machine with a public address, and port 8449 open there for UDP and TCP. Its
  verification is workload readiness, not a test through the public address.
- `foundation`: the explicit Cilium-only profile. It is never substituted for a
  failed or unavailable full profile. Its pinned Cilium build is an upstream
  development candidate, not a GA release.

Full profiles require the exact catalog file and its SHA256 through
`PILLARS_PROFILE_LOCK` / `PILLARS_PROFILE_LOCK_SHA256`. Public catalogs pin HTTPS
bundle URLs and image digests; local-only catalogs require the explicit lab
opt-in `PILLARS_ALLOW_LOCAL_ARTIFACTS=true`. The committed public candidate catalog
has verified component sources, but a fresh installation using the final public
installer/task release tuple remains separate acceptance. Build and CI success
alone do not establish that public delivery passed.

Build with `cargo build --locked`; see [CLI.md](CLI.md) and
[release/README.md](release/README.md) for commands and checked downloads. The
installer, native tasks and HTTP clients need no runtime kubectl, Helm or Python.
Each product renders and publishes its own component files; see
[release/PRODUCTS.md](release/PRODUCTS.md). Existing PublicEdge and Fabric runtime
controllers still use Python, and Among runtime uses Go: the whole network stack
has not been rewritten in Rust.

SSH/server bootstrap, arbitrary Helm values, CNI migration and data purge are not
implemented. Start from a no-CNI cluster or this product's owned Cilium. Read-only
checks reject common foreign primary CNIs and Ready nodes without owned Cilium;
kube-proxy is not classified as a CNI. OS/portmap prerequisites and actual CIDR
compatibility still require target validation. Fabric defaults to observe-only;
no BGP/route-write qualification is implied.

The UI/HTTP engine is a local, bounded, single-operator service with local session
and origin guards. Production public/multi-tenant authentication is absent. Keep
the host endpoint on loopback (default `127.0.0.1:17900`); container development
may listen internally on `0.0.0.0` with its host port restricted to loopback.

`POST /v1/plans` accepts `{kubeconfig, inputs, profile, namespace, settings}` and,
for edge, the private enrollment object. Network inputs are exactly podCIDR,
serviceCIDR, apiServerHost, apiServerPort and kubeProxyReplacement (currently
false), each prefixed with `network.`. Profile settings use their closed catalog
schema. Credentials embed a CA and client certificate/key or bearer token;
external exec plugins/file references are rejected. Credentials remain in memory
and are excluded from receipts. API connection export writes private token/CA
files to a new directory and requires explicit HTTPS origins; it never guesses
Internet reachability or exports the Kubernetes identity.

`POST /v1/jobs` takes `{planID, digest}`. The same plan ID is idempotent. Ownership
checks, a cluster Lease and non-forced SSA fence writes. Partial progress remains
on failure; there is no destructive automatic rollback. Private checkpoints use
atomic rename and fsync. After restart, replan identical unfinished work to resume.
A new approved plan starts fresh reconciliation even for a previously completed
matching digest, allowing removed workloads to be rebuilt using retained data.
Old completed history is not silently reattached as successful repair.

`GET /v1/jobs/{jobID}`, `/resume` and `/verify` expose progress and scoped evidence.
Foundation verification checks Cilium/operator readiness. Full profiles also use
native API/TLS and limited DNS/HTTP/Agent-Hub evidence described in the receipt.
Applied resources, workload readiness and consumer evidence are distinct states.
Default idle installation creates no business Peer/Policy/Service. Neither
`consumer_passed` nor the lab results establish public DNS delegation, arbitrary
business traffic, cross-cluster QUIC data transfer, production isolation or GA
suitability. Broader failure-injection qualification remains necessary.

### Retained resource removal (candidate maintenance command)

`uninstall-plan` reads the selected management, edge or outside-computers profile and freezes exact
resource names, UIDs and resourceVersions. It never deletes anything. Review the
JSON and its digest, then invoke `uninstall-execute --plan-file PLAN.json
--expect-digest DIGEST --approve` with the same kubeconfig, configuration, release
catalog and private state directory. Plans expire after 15 minutes. Every write
uses the shared cluster Lease, rechecks cluster identity and ownership, and sends
Kubernetes DELETE preconditions for both UID and resourceVersion. A resource
changed, recreated, foreign, terminating or newly appeared since review stops
execution; no force deletion or finalizer removal is available. A stopped run
may have partial progress; inspect the original plan and replan before another
explicit approval. To refresh after partial progress, use `uninstall-plan
--plan-file PREVIOUS_PLAN.json --expect-digest PREVIOUS_REVIEWED_DIGEST` and review
the new digest before executing it. Historical ancestor UIDs must still be
confirmed absent; surviving UIDs and semantic fingerprints must still match.
New children need current ownerReference lineage to a previously approved UID.
Selector matching alone never adopts an orphan; if that lineage cannot be
proved, the tool refuses to chase it and requires explicit owner investigation.

The default retains Cilium, every Namespace, CRD, Secret, ConfigMap, PVC/PV,
AdvancedFabric, runtime intent and observations. Only profile-declared managed
workload controllers, Services, ServiceAccounts, Roles/Bindings and the exact
`pillars-invitation-task` / `pillars-consumer-task` identities can be targeted.
There is no namespace-wide deletion, label-wide deletion or secret enumeration.

Deletion uses **Orphan** propagation to prevent implicit garbage collection from
deleting customer Secrets/PVCs. The plan also freezes each approved workload's
ReplicaSet/Job/Pod descendants by UID ownerReference lineage. Execution removes
root controllers first, waits for their absence, then removes frozen child
controllers and Pods. This prevents live controllers from replacing deliberately
deleted Pods. No Secret/PVC is included in that graph.

Garbage collection can remove a deleted parent's ownerReference and therefore
change a child's resourceVersion. This is the sole permitted RV relaxation:
the child UID and semantic hash (spec, labels, annotations, finalizers and other
non-status content) must match, references may only be removed for already
approved and confirmed-gone owner UIDs, and the freshly checked RV becomes the
conditional DELETE precondition. Added owners, semantic changes, recreated UIDs
or unrelated RV changes stop execution. A newly created matching Pod is never
automatically chased; the receipt reports incomplete and requires replanning.

Only an end-of-operation inventory showing every approved runtime object absent
and no unplanned matching runtime sets `workloadsStopped: true`. This is a
retained uninstall, never data purge. A plan, mock test, or accepted DELETE alone
is not evidence of a successful real-cluster uninstall. Shared workloads with
foreign owner references are rejected rather than adopted or deleted.

Retained credentials and runtime intent permit reinstalling the same customer
profile. Keep their backup and the original release/configuration; reinstall
recreates managed controllers while preserving init-once identities and owner
configuration. No retained resource is reset to a new default by this command.
Actual deletion acceptance requires an explicitly authorized isolated fixture.
The disposable edge fixture passed reviewed runtime removal with retained identity,
customer Secret, namespace, CRD and Cilium checks; management and preserved customer
clusters were read-only controls. With completed-history fresh-plan reconciliation
(8a8422b), reinstall using the original state and configuration also passed 38/38
as a new approved job: all 8 original identity UIDs/data and all 10 Secrets
remained, 3 product Pods and the node were ready, and no new invitation was minted.
This recovery evidence depends on the combined installer fix; it does not imply
that older binaries reattached to a completed checkpoint can repair removal.

## Explicit read-only bundle cache

Set `PILLARS_BUNDLE_CACHE_DIR` to an operator-provisioned, read-only directory.
Store each exact published bundle as `<bundle SHA256 hex>.bundle.json`. The
original pinned catalog remains unchanged; every local file must match its
catalog hash, component identity and schema. A missing, corrupt, oversized or
escaping file fails closed; a configured cache never falls back to downloads.
This changes artifact transport only, not public/local-only release semantics.
