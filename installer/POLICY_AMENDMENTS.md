# Customer recipe policy amendments

An installed customer recipe can add explicit, existing scalar `/spec/` or
`/data/` upgrade pointers through a separate policy-only upgrade. Existing pointer
order must remain an exact prefix. Retained objects and shared CRDs cannot gain
upgrade pointers. Missing, object, array, metadata and overlapping pointers remain
forbidden.

Plan and approve this amendment with the normal native installer and its reviewed
digest. Every document, resource order, UID, ownership disposition, retained flag,
identity reference and other recipe field must remain unchanged. The installer
reconciles the unchanged graph and commits the amended recipe through the existing
installation record CAS. It does not bypass ownership or adopt resources.

Only after that amendment succeeds may a second, separately planned upgrade change
one of the newly authorized scalar values. An amendment cannot simultaneously
change even a previously authorized value, append resources, or add identity
references. This separates review of future edit authority from an actual runtime
configuration change.

For each phase, use `pillars-installer plan --kubeconfig ... --config ...
--state-dir ... --receipt plan.json`, inspect its digest, then `pillars-installer
install --kubeconfig ... --config ... --state-dir ... --approve --expect-digest
REVIEWED_DIGEST`. The second phase supplies the successfully committed amended
recipe as its baseline. For example, first authorize the existing `runAsUser`,
`runAsGroup` and `runAsNonRoot` scalar leaves without changing their values; only
in the next reviewed plan change those values. Never edit the installation
record directly to grant pointers.
