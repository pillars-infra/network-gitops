# Patched Cilium operator

The same Cilium operator source as `releases/lock.yaml` (`b790b432054017f157d678d9f6f1619ae0dc046c`) with one patch.

**Problem ([#473](https://github.com/pillars-infra/network-gitops/issues/473)).** The operator looks up the Gateway API CRDs once, while it starts. A restarting API server can answer that lookup with 401 or 403 until its authentication and RBAC caches have synced. Upstream reads this as "CRDs not installed" and turns Gateway API off for the life of the process. The operator still passes its health check and can still become leader, so new and changed routes are ignored until somebody restarts it. The code is unchanged in v1.20.6 and v1.21.0-pre.5.

**Change.** 401 and 403 are retried like other transient errors. If they last 30 seconds the operator exits, and the kubelet starts it again. Transient errors on the optional CRDs are retried too, instead of dropping that route kind.

**Trade-off.** An operator that really lacks `get` on `customresourcedefinitions` now restarts repeatedly instead of running without Gateway API. The chart grants that permission without a name list. Confirm it on the target cluster before a rollout.

**Build.** The `Patched Cilium operator` workflow applies the patch to the pinned commit, runs the Gateway API tests and builds the image with the upstream Dockerfile for linux/amd64. A pull request publishes nothing. A push to main publishes the image and prints its digest. No cluster changes until a customer recipe selects that digest.

**Roll out.** Change only the operator image scalar in the customer recipe through the native installer, and record it in `installer/RE8CH_ROLLOUTS.md`. The Deployment replaces its replicas in steps. Afterwards check that a new HTTPRoute is accepted at its current generation. A ready Deployment is not enough.

**Undo.** Put the previous digest back the same way. Routes that are already programmed keep serving in both directions.

**Retire.** Drop this directory once the pinned upstream version contains an equivalent fix.
