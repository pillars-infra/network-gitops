# Customer-owned network installation

The customer supplies a cluster identity, digest-pinned chart and values. No
service-backend deployment, RE8CH account, credential issuer, API or registry is
required. Run the installer in the customer's reviewed CI environment with its
own Kubernetes permissions and private artifact storage.

## Shared core and adapters

`operations/releases/chart_inputs.py` acquires and verifies chart archives and
renders Helm templates. It has no RE8CH identity or target resolution dependency.

- The existing `compile_helm.py` adapter reuses this core and retains RE8CH's
  GHCR restriction, protected rendering, inventory and Cloud SSA authorization.
- `customer_install.py` uses the same core with a caller-selected OCI registry
  or local archive, then creates a private immutable installation plan. Its
  standalone SSA adapter uses the customer's explicit connection and identity.

These adapters serve different installations. The customer entry point must
not become a second writer for existing RE8CH production objects. Existing
resources without this installer's ownership label reject; there is no adoption
or force-conflict option. Existing product source remains in its owning repo.

## Configuration

Requirements: Python 3.10+, PyYAML, Helm and kubectl. The source revision and
tool versions must be pinned in the customer's CI. Authenticate a private OCI
registry with Helm's native credential mechanism; credentials do not enter the
configuration or installation plan.

The execution identity needs discovery and `get` on `default/Service/kubernetes`
to bind the target, plus `get/create/patch` on the reviewed inventory and watch
access for workload rollout observation. Bootstrap additionally needs the exact
CRD, namespace or RBAC permissions required by the chart. The installer neither
creates an administrator identity nor grants itself permissions.

```yaml
version: 1
installation: customer-network
namespace: customer-network
chart:
  path: charts/network-chart.tgz
  sha256: <64-character SHA-256 of the chart archive>
values:
  # Product-specific network settings and digest-pinned workload images.
  enabled: true
```

Local chart paths resolve beneath the configuration directory. Alternatively,
replace `path` with `oci: oci://registry.example.com/charts/network@sha256:...`;
retain `sha256` to verify the downloaded archive separately from the OCI digest.
Use reviewed chart bytes and values, never floating chart/image tags. The
namespace must already exist unless the chart explicitly declares it and the
bootstrap operation creates it.

```sh
python operations/releases/customer_install.py prepare \
  --config customer/network.yaml \
  --kubeconfig /private/customer-connection.yaml --context customer-cluster \
  --plan /private/artifacts/network-plan.json
```

Preparation reads the actual Kubernetes version and default Kubernetes Service
UID, renders once and prints only a plan digest and object count. The plan binds
the cluster UID and contains all rendered configuration, so it is private.
The caller reviews that exact plan and transports it using their own artifact
store. A supplied digest checks integrity against that reviewed artifact; it
does not replace the customer's artifact signature or CI approval policy.

```sh
python operations/releases/customer_install.py apply \
  --kubeconfig /private/customer-connection.yaml --context customer-cluster \
  --plan /private/artifacts/network-plan.json --digest sha256:<reviewed-digest> \
  --receipt /private/artifacts/network-receipt.json
```

Apply never renders or fetches charts. It rechecks the target UID and rejects
foreign ownership. New resources use create-only requests, followed by native
kubectl client-side-to-server-side ownership migration. Updates bind the current
UID and resourceVersion and use SSA without force. Numeric resource quantities
are normalized before plans are saved. Controller-induced version races permit
at most three attempts, always retaining the first observed UID and refreshing
the version before execution. Replacement and SSA field conflicts still stop
delivery. Private receipts report version retries; failed command diagnostics
are written beside the receipt with owner-only permissions.

Bootstrap resources (including CRDs, namespace, RBAC and other cluster-scoped
objects) additionally require `--bootstrap` and sufficient native Kubernetes
permissions. The plan is still the exact authorization inventory. Namespace,
CRD, RBAC and runtime stages execute in order, with server dry-runs before each
stage. CRDs wait for Established before their instances are processed. This is
a staged operation, not a transaction: a later failure can leave earlier
resources applied. The private receipt retains `failed-or-partial` on failure.

## Lifecycle and limits

This is a rendered-chart SSA installation, not a Helm release. Helm hooks,
generated Secret objects, storage objects and admission/API-extension webhooks
are rejected rather than silently dropped. Supply existing credentials through
the chart's supported external-secret references. Chart support must be
qualified against this boundary before offering a product preset. Templates
are rendered with installation semantics; Helm release history and arbitrary
Helm install/upgrade hooks are not emulated.

Replay the same plan to reconcile the same declared inventory. Prepare and
review a new plan for a configuration or chart update. A previous accepted plan
can restore its declared fields through the same path. There is no automatic
rollback, pruning or uninstall: CRD/schema changes, removed resources and
irreversible network operations need an explicit reviewed migration. Do not
describe this mechanism as transactional rollback.

Receipts distinguish delivery from verification. Deployment/DaemonSet/StatefulSet
rollouts are observed; an applied resource or successful rollout does not prove
network reachability. `functionalVerification` remains `unverified` until the
customer performs product-specific DNS, ingress, egress or cross-cluster probes.
Do not publish plan contents, connection files or raw runtime output.

## Acceptance

The opt-in integration test uses a separately created disposable kind cluster,
with no RE8CH APIs or local ambient cluster context:

```sh
NETWORK_CUSTOMER_TEST_KUBECONFIG=/private/kind-test.yaml \
NETWORK_CUSTOMER_TEST_CONTEXT=kind-network-product-acceptance \
python -m pytest -q tests/test_customer_install_integration.py
```

It exercises first installation, CRD/RBAC bootstrap authorization, custom
resources, replay, configuration update, restoring a previous plan, stable
Service UID, real HTTP consumer requests, and rejection of a changed digest,
wrong cluster identity, foreign ownership and conflicting external field edits. This proves the standalone
delivery mechanism; it does not qualify Cilium replacement, RouterOS, public
DNS, PublicEdge or AmongCluster production compatibility. Those product presets
need their own prerequisites and functional acceptance before live migration.
