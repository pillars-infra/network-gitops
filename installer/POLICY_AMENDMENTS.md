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

## PublicEdge v0.8.19

Use the customer-owned baseline and the attested [release manifest](https://github.com/pillars-infra/public-edge-manager/releases/tag/v0.8.19) outside the checkout. Verify the release attestation and confirm the installation UID through the customer's reviewed binding. Run `python installer/release/prepare_publicedge_upgrade.py BASELINE MANIFEST NEW_FILE --target-uid UID` inside that private environment.

The helper checks the pinned manifest hash, prior image digest, namespace, ownership and the six workload identities. It only prepares input. A policy-only result must first be committed by a separately approved native installer operation. Repeat with the freshly accepted baseline. An image-only result still requires native plan validation and approval against the returned plan digest. The file checksum is not the plan digest. Never edit a mounted credential, overwrite a signed catalog or resume the retired Helm writer to deliver the update.

Check the running digest, lease duration and both authority observation paths after rollout. Keep the previous immutable digest and private recipe for conditional rollback.

## Relieving a node

`python installer/release/prepare_node_relief.py BASELINE [NEW_FILE] --target-uid UID` prepares two changes that fit these rules. Without `NEW_FILE` it only prints them.

- `--pinned-deployment NAMESPACE/NAME` stops a Deployment with `nodeName` from being evicted, and recreated every few minutes, while its node is unreachable. Arrays cannot grow, so it reuses an existing key-only `NoSchedule` toleration. It does not cover a node that reports `NotReady` itself; the chart does.
- `--daemonset NAMESPACE/NAME --leave-node NODE` takes a DaemonSet off one node. The list cannot shrink, so the entry becomes a duplicate of another node in it.

Commit the policy-only result with a full install first. Run the helper again on that baseline and install the values with the printed `writeIds`. Existing stuck Pods are not deleted.
