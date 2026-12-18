# Customer steady-state mode

Customer planning and job execution require list access to Nodes and DaemonSets and an installation-owned kube-system/cilium DaemonSet. A missing or foreign CNI blocks the plan (cniVerified=false). This inventory check does not prove Hubble or forwarding health. Complete the [Atlantic migration](../docs/atlantic-cilium-migration.md) before enabling this check on existing flannel clusters. No automatic CNI migration occurs.

After an explicit one-time promotion, ordinary `plan` / `install` use
`profile: "customer"`. They do not read migration state, RE8CH contracts,
legacy release locks, node inventory or a default management catalog.
The customer keeps the recipe and catalog files in their own artifact storage.
Download and verify them before invoking the local CLI.

The configuration contains `customer.targetUID`,
`customer.record: {namespace: "kube-system", name: "pillars-network-installation", uid: "…"}`,
`recipeSha256`, `recipeFile`, `baselineRecipeFile`, `catalogFile`, and
`catalogSha256`. File paths are local paths; use absolute paths.
`baselineRecipeFile` must match the recipe commitment in the live product record.
The catalog is a JSON object with `schemaVersion: 1`, `profile: "customer"`, and
`recipeSha256`; its SHA is over the exact downloaded file bytes.
Recipe SHA is over canonical JSON (recursively sorted object keys, compact UTF-8).
All SHA values use `sha256:` followed by 64 lower-case hexadecimal digits.

```sh
pillars-installer plan --config customer.json --kubeconfig customer.kubeconfig --state-dir private-state
pillars-installer install --config customer.json --kubeconfig customer.kubeconfig --state-dir private-state --expect-digest REVIEWED_PLAN_DIGEST --approve
```

The recipe lists exact Kubernetes resource paths, stable logical IDs, expected
resource UIDs, dispositions, approved scalar `upgradePointers`, and existing
Secret namespace/name/UID/key references. Secret documents and values are never
part of the recipe. `init-once`, `shared-crd` and explicitly retained resources
are read-only. Ordinary upgrades may change only approved pointers; resource
identity, namespaces, ownership and retained configuration remain fixed.
New resources must be appended explicitly with `creation: "must-be-absent"`
and empty `expectedUID`. Planning requires absence. Execution uses atomic POST;
a conflict is refused, never adopted. The returned UID is committed to the
product record and is mandatory on later reconciliations.

An explicitly new `apiextensions.k8s.io/v1` CRD may be appended with
`ownership: "shared-crd"`, `retain: true`, `creation: "must-be-absent"` and
empty `expectedUID`. The native engine creates it once with atomic POST,
commits its returned UID, and waits for that exact compatible CRD to become
Established before proceeding. A preexisting unrecorded definition is refused.
Later reconciles only check its UID and schema compatibility; they never patch
or delete it. A names conflict or establishment timeout retains the checkpoint
and prevents dependent resources from being applied. This does not enable new
Namespace creation or relax any existing retained-resource upgrade rules.

An absent namespaced `v1/ConfigMap` may likewise be initialized explicitly as
`init-once`, `retain: true` and `must-be-absent`. After its UID is committed,
customer API/CLI edits to its data are retained; reconciliation never resets
this runtime configuration. This allowance does not apply to Secrets,
Namespaces or any unrecorded preexisting ConfigMap.

Each existing-resource write checks its UID and uses current resourceVersion
with non-forced server-side apply under `pillars-installer`. The existing
cluster Lease and private state lock coordinate the operation. The product
record contains only commitments and a small UID map; it never embeds the
whole recipe or private identities. After a successful upgrade, retain both
old and new recipe artifacts and use the newly committed recipe as the next
baseline. A crash between creating a resource and committing its UID fails
closed and requires explicit operator recovery; the next run does not adopt it.

Any product record, including a partially finalized record, blocks default
foundation/management/edge installation. Customer/pending markers also block
ordinary resource writes, including cached plans. Customer reconciliation
requires the locked record UID and matching baseline commitment.

`verify` reports owned workload readiness separately from business traffic.
It does not certify external DNS delegation, QUIC traffic or application
behavior. This mode does not implicitly delete resources or repair a missing
retained identity; such ownership changes require a separate reviewed action.

The Kubernetes Deployment controller owns the root
`deployment.kubernetes.io/revision` annotation. The apply projection omits only
that annotation on `apps/v1` Deployments, including historical recipes that
retain its old value. Recipe files, commitments, business fields and approved
upgrade pointers stay unchanged. Fresh customer exports omit the counter.
Other annotations and resource kinds retain their normal ownership rules.

For an opt-in real API regression after a completed rollout, run
`installer/tests/contracts/check_customer_revision.py` with the customer's exact
target UID, Deployment API path, existing recipe and native binary. It requires
a historical recipe revision that differs from the live controller counter,
then reconciles twice and verifies unchanged recipe bytes, UID, spec and live
revision. It never starts a rollout or injects a failure. Detailed output belongs
in a new private directory. Python/kubectl are test-only dependencies.

## Customer API endpoint certificates

An explicit component API identity request can include
`"dnsNames": ["api.customer.invalid"]` alongside its Kubernetes `service` name.
Up to sixteen unique non-wildcard DNS hostnames are accepted; IP literals and
URLs are rejected. The requested names are bound into the reviewed identity
plan digest and added to the generated server certificate SANs. Existing
identities are never rotated implicitly: a retained certificate lacking a
requested name causes initialization to stop. Requests omitting `dnsNames`
keep their previous serialization and behavior. Clients still verify the
server name and the customer's own CA.

## POST-created resource ownership

For non-retained `infra-managed` objects explicitly created with
`creation: must-be-absent` and no pre-existing UID, native delivery commits the
returned UID before establishing its first same-value server-side Apply.
After a real `pillars-installer` Apply entry exists, the installer can remove
only its own same-API-version, primary-resource Update entries using a
metadata-only JSON Patch guarded by UID, resourceVersion and the complete
managedFields array. All foreign, other-version and subresource entries remain
unchanged. Adopted or retained objects are excluded. Subsequent applies still
use `force=false`; foreign conflicts remain errors.

An older POST-created object with no Apply entry must first reconcile its
unchanged recipe before an approved value change. Interrupted first Apply,
controller resourceVersion races and rejected ownership CAS remain recoverable
failures with the recorded UID preserved; no implicit adoption or conflict
forcing occurs. Opt-in isolated API regressions are available with
`PILLARS_OWNERSHIP_TEST_KUBECONFIG` and
`cargo test --bin pillars-installer real_api_ -- --ignored --test-threads=1`.
These tests require a disposable loopback cluster with no installation record;
they never run against a production target.

## Native lifecycle declaration

A successful customer reconcile atomically commits `runtimeReceipt` in the existing
installation record after every recipe task completes under its healthy lease.
It contains only the compiled release/source version, `outcome: applied`,
`verification: not_inferred` and UTC observation hour. A failed apply or rejected
record CAS does not refresh the previous successful declaration. This is proof
of native delivery, not workload readiness or consumer traffic. Older kernels
without this producer cannot create fresh declarations.

Nothing is sent to Pillars by this write. Public reporting remains opt-in; a
dedicated read identity may reduce this exact record to its public allowlist.
The record, recipe, identity references and exact event times remain private.

### Customer revision custody

Run release/stage_customer_upgrade.py in customer custody with the active config,
recipe, catalog, signed release manifest and a fresh installation ConfigMap receipt.
Use --mount-for with the installation reference. Mount the four private outputs
read-only under revisions/<installation>/<recipe digest hex> beside the active
configuration. Plan and approve this revision through the native installer.

After native completion, obtain a fresh committed installation record. Run the
same command with the original active files and --promote-revision set to the
same digest instead of --mount-for. This recomputes the successor and requires
the committed recipe and catalog hashes. Publish the resulting four files
together through the customer storage authority with the original active version
as the compare-and-swap precondition. Map config.json to the active config name.
The tool only prepares private files. It never writes active storage or Kubernetes.
Read back the commitments before proceeding to a separate image transition.

### Customer-owned POSIX catalog

For a single installation per private store, use a trusted local owner and a
filesystem supporting flock and atomic rename. Keep the store outside Git.
The initial current symlink must point to a relative pending-* directory from
stage_customer_upgrade.publish containing <installation>.json, recipe.json,
baseline-recipe.json and catalog.json. Mount the store read-only for consumers
and configure them to open files through current on each request. Mounting the
resolved generation directly pins the old files. Serialize readers during
promotion if they open multiple files. Never use this adapter on a Kubernetes
projected volume.

Run release/customer_file_catalog.py with --store, --installation, --expected
(full active recipe sha256 digest), --manifest and --receipt. Supply a fresh
native installation record directly from the trusted owner after each apply.
Use --atlantic-session only with the reviewed Atlantic manifest. Stage first,
plan the returned recipeRevision, then submit the approved native plan. Repeat
the file command with --promote-revision and the new applied receipt. The owner
must authenticate the receipt source. The adapter verifies its commitments
locally and never issues cluster requests. Keep old generations private.

### Scoped replay of existing managed resources

Set optional `customer.writeIds` in the install configuration to a nonempty
array of unique recipe resource IDs. The installer preflights the full recipe,
then writes only selected managed documents in recipe order plus normal lease
and installation record updates. The plan binds the list and catalog digest.
Check the returned IDs and task count before approving. Unselected resources
must be unchanged from the committed baseline. Creation, policy amendments,
identity changes and retained resources require their usual full workflow.
Omitting the field preserves full reconciliation. A scoped receipt does not
verify convergence of omitted resources.

On HTTPRoute v1 replay the installer fills omitted Gateway parent group and kind,
Service backend group and kind, and backend weight in the submitted copy.
Explicit values and the committed source remain unchanged.

For migrated k3s customers with residual Flannel VXLAN annotations, inventory
also reads the kube-system Cilium configuration, CiliumNodes and Cilium agent
Pods. It requires installation-owned exclusive Cilium, the CiliumIsUp condition,
matching Node UID and Pod CIDRs, and a Ready agent of the owned DaemonSet on
each annotated Ready node. A NodeStatusUnknown node can retain its recorded
binding without reporting live readiness. Verify the actual CRI network on
online hosts during migration. The inventory cannot inspect host files.
Bootstrap and foreign DaemonSet checks remain strict.
