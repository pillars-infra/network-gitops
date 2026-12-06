# Explicit legacy adoption: snapshot review milestone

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

Before an executable adoption phase can be enabled, it must acquire the shared
cluster writer fence, read and revalidate every pinned handoff and object,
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

First unchanged-desired-state reconcile and signed legacy artifact admission are
still under implementation. No version upgrade or production adoption has been
validated by these unit tests. Snapshot review/reservation are not deployment.
