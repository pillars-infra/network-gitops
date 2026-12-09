# Explicit source-bound legacy adoption

`pillars-adoption POLICY.json PRIVATE-SNAPSHOT.json` validates an explicitly
reviewed legacy inventory offline. It performs no network requests or writes.
It does not enable foreign CNI installation, claim resources, release an old
writer, authorize an upgrade, or establish runtime adoption.

Each policy object pins its exact API path, UID, resourceVersion, SHA256 of
canonical JSON declarative content, previous installation annotation (including
explicit null), and an exact nonempty managedFields manager allowlist. Snapshot
and policy must match one target cluster UID and exactly the same object set.
The digest includes data, spec, RBAC rules/subjects and declarative metadata;
only status and API bookkeeping are excluded. Secret contents stay in the
customer's private snapshot; output contains only identity/digest commitments.
Protect both files as customer-private material; do not publish them as evidence.

The handoff authority is separately pinned. Supported evidence is an explicitly
suspended Flux v1 Kustomization / v2 HelmRelease, or a ConfigMap containing an
exact legacy SSA release's suspended accepted-state.json. An allowlisted manager
alone does not prove its writer stopped. This review does not establish that
other writers are absent; the owner must enumerate all reconciliation sources.

An executable adoption phase requires the explicit legacy suspension/CAS-marker
barrier and native installer coordination, with fresh validation of every pinned
handoff and object. It does not assume the legacy shared-v1 Lease exists. It must
server-side dry-run exact metadata-only JSON Patch operations, then require a
fresh explicit approval. Patch tests must bind UID and resourceVersion. Never
force SSA, replace spec/data/identities, disable the ordinary CNI guard, or infer
compatibility with the default catalog. A retained live configuration must first
be represented by a reviewed product configuration; ownership alone must not
allow a later ordinary install to overwrite that configuration.

A rollback must reverse only the recorded ownership metadata under UID/RV CAS,
verify unchanged live declarative content, and leave old writers suspended until
the new writer is fenced and the owner explicitly approves restoring the old
writer. A stale snapshot, partial write, missing owner, or rollback drift must
fail closed. Existing bootstrap and already-owned installation paths are unchanged.

Native phases currently implemented (production use requires root review):

- `plan-live POLICY KUBECONFIG NEW-PRIVATE-SNAPSHOT`: customer-CA-only native
  HTTPS reads, target and full inventory verification, metadata-only server
  dry-run and a second drift check. Snapshot output is exclusive-create 0600.
- `reserve-live POLICY KUBECONFIG --approve POLICY-SHA NEW-PRIVATE-RECEIPT`:
  require the actual state authority's
  `infra.pillars.io/handoff-protocol=suspended-state-cas-marker/v1`; acquire the
  native installer Lease; verify old suspended accepted/applied state; dry-run
  and UID/RV-CAS claim `infra.pillars.io/adoption-handoff=POLICY-SHA` on the
  state authority, then reserve each exact resource's `adoption-target` marker.
  The reviewed old executor must reject every write (including resume/reset)
  while that handoff marker exists. This code never assumes shared-v1 is enabled.
- `rollback-live POLICY KUBECONFIG --approve POLICY-SHA PRIVATE-RECEIPT`:
  under native coordination, validate exact original declarative content and
  reservation ownership, dry-run removals, CAS-remove reservation metadata,
  verify all original hashes again and only then remove the handoff marker.
  The legacy writer remains suspended; this does not resume it.

A reservation is not normal installation ownership: `installation` annotations
are untouched and ordinary CNI/foreign-owner guards are unchanged. This prevents
reservation from accidentally unlocking default-catalog overwrite. Checkpoints
record pending outcomes before writes. Failure retains the old-writer marker and
requires explicit recovery; no deadline automatically resumes the old writer.

Native preserved-state reconcile and field handback rollback are implemented in
the normal phases below. No version upgrade or production adoption has been
validated by these unit tests. Snapshot review/reservation are not deployment.

## Reviewed configuration and normal phases

`pillars-adoption observe --config TEMPLATE --kubeconfig FILE --receipt NEW-CONFIG`
reads only the exact source-signed resource inventory using API discovery and the
explicit target cluster UID. It produces a private proposal with current UID/RV,
content digests and observed manager names. Every `relinquishManagers` starts
empty: observation never approves a historical writer. The owner must review
those names and choose precisely the inactive delivery managers whose desired
fields should move. Status/controller fields must not be selected casually.
Suspend through the reviewed old workflow and observe again after its concurrency
queue has drained. A stale RV or changed accepted artifact requires a new review.

The public runtime interface is:

```sh
pillars-adoption plan --config CONFIG --kubeconfig FILE --state-dir DIR --receipt NEW-PLAN
pillars-adoption reconcile --config CONFIG --kubeconfig FILE --state-dir DIR --receipt NEW-RESULT --approve --expect-digest FULL-CONFIG-SHA
pillars-adoption rollback --config CONFIG --kubeconfig FILE --state-dir DIR --receipt NEW-RESULT --approve --expect-digest FULL-CONFIG-SHA
```

The config has exactly `profile: "legacy-adoption"`, `policy`, and `artifact`.
`policy` contains `targetUID`, `objects` and `handoff`. Each object has `path`,
`uid`, `resourceVersion`, `contentSha256`, `previousInstallation` (explicit null
if absent), `allowedManagers`, and `relinquishManagers`. `handoff` contains a
separately pinned `pin`, `releaseId`, `acceptedDigest`, and `appliedDigest`.
`artifact` is the exact trust anchor emitted by owner preparation below.

Planning first admits the approved original artifact, then performs exact live
preflight and server dry-run. It stores the private source-bound snapshot under
an exclusive state-directory lock. Approval binds the entire config, including
artifact/source/preparation pins and every owner/manager selection.

Reconcile applies original signed desired values with no force. API defaults and
unrelated fields remain unchanged. Before relinquishing a selected legacy
manager, it projects and retains that manager's fields outside the new manager's
source-derived field set; it never empties a whole manager indiscriminately.
Server dry-run and read-back must prove the complete original configuration is
unchanged. Structural map/list identity markers are not mutable value fields.
Status subresources are excluded from transfer. Any unsupported field projection,
remaining value-field overlap, drift or conflict fails with the old writer fenced.

Rollback restores each selected manager's exact original field projection from
the pinned private snapshot. It verifies other owners protect every native value
field before native relinquishment, then removes metadata reservations with CAS.
It never resumes the old writer automatically. A successful first reconcile means
preserved state and field handoff; `versionUpgraded` remains false and normal
installer ownership stays locked. This is not a workload version upgrade or
business traffic acceptance.

## Original artifact preparation

`installer/build/prepare_adoption_artifact.py` is a build/owner CI helper, not a
runtime dependency. It requires the original immutable OCI manifest, original
layer and original release bundle. It verifies the explicit SHA of the official
cosign executable, its exact certificate identity/issuer and source commit, then
binds raw OCI → layer → original bundle → canonical objects/inventory/source.
It never substitutes a live snapshot for signed desired state.

Its output contains `oci-manifest.json`, `layer.tar.gz`, `release.bundle`,
`preparation-receipt.json`, `signature-verification.json`, and a
`prepared-anchor.json`. The reviewed anchor pins `directory`, `reference`,
`ociManifestSha256`, `layerSha256`, `payloadSha256`, `sourceRevision`,
`certificateSourceCommit`, and `preparationReceiptSha256`. Mount prepared bytes
read-only in any customer-chosen directory. The fully native Rust runtime has no
Python/cosign/gh/oras/Docker-host or RE8CH account dependency. It checks exact
approved bytes; it does not pretend a JSON signer field authenticates itself.
Absent, unreadable, changed, unsigned or wrong-source preparation fails closed.
For opaque restricted SOPS envelopes, preparation accepts explicit `--sops` and
`--sops-sha256`. It verifies original ciphertext signatures before invoking the
pinned official SOPS child with the owner's existing key custody supplied only
in its process environment. MAC/identity/pinned-image checks must succeed. It
never exports, serializes or returns the key. The anchor additionally pins
`materializedObjectsSha256`; the preparation receipt binds original ciphertext
objects, private canonical plaintext objects and the materializer binary hash.
Runtime verifies both the original signed cipher chain and that approved
materialized plaintext identity/inventory. Plaintext is not represented as the
original signed object bytes, and no live-state fallback is allowed.

Guarded real-API tests explicitly require the disposable
`pillars-infra-acceptance` single node and expected namespace UID. They cover
ConfigMap preservation and a replicas-zero Deployment with list selectors,
image/env/ports, API defaults, separate outside fields, no-conflict native image
dry-run, UID/configuration retention and field/metadata rollback. These synthetic
fixtures never claim production Cilium adoption or a production signature.

## One-time migration boundary

This binary/profile is a one-time migration transaction, not the permanent
product configuration or a parallel legacy reconciliation service. A successful
preserved-state handoff keeps `migrationOnly=true`, `versionUpgraded=false` and
`cleanProductInstallationEstablished=false`. It does not satisfy a final clean
product installation. After explicit reviewed native product configuration and
new artifact rollout/read-back, the operator must switch the installation binding
to that product, retire the legacy writer/source, and retain old contracts only as
inactive audit history. Daily product operations must not depend on old contracts.
No Flux controller is installed or needed by these paths.

Prepared artifact references support strict generic OCI `host/repo@sha256:...`,
including customer Harbor registries. They forbid embedded credentials, query,
fragment, control characters and path traversal. Runtime still reads only pinned
local prepared bytes; changing a reference never enables arbitrary runtime fetch.
GitHub OIDC is an explicitly supported original publisher evidence type, not a
RE8CH/GitHub login requirement for the customer runtime.

### Explicit approved live baseline

For an existing installation whose reviewed live values differ from its original
signed release, set `"baselineMode": "approved-live-snapshot"` in the private
legacy-adoption config **before observe and review**. Observe remains read-only;
its proposal must still be reviewed and approved through an exact native plan
digest. Every object path, UID, content hash, target identity, original signed
inventory and legacy suspended-writer fence remain mandatory.

This mode applies the approved private snapshot values, including API defaults,
current env values and route arrays, with no-force SSA. It does not rewrite the
original signed artifact or claim that the live values were signed. Receipts mark
`signedSourceProvenanceOnly: true`, the approved snapshot commitment and
`versionUpgraded: false`. Export/finalize carries this same approved baseline into
the independent customer recipe. Omitting the mode retains strict original-value
matching. This is a one-time migration option, not a normal customer reconcile
setting or a guard bypass.
