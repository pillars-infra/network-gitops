# Packet notification preflight

Both pinned customer inputs disable Cilium monitor aggregation. The separate
values file supplies the same change to the native staging tool. Atlantic
uses a maintenance-managed input. Check the running CNI before staging.
Neither a rendered chart nor a committed receipt proves packet delivery.
Use the existing cluster-specific release path and a maintenance window.
Keep the previous values for rollback. Do not migrate a foreign CNI here.

From each installation's approved read-only context, check the effective
configuration before starting a measurement.

```sh
kubectl --context "$CUSTOMER_CONTEXT" -n kube-system get configmap cilium-config -o json |
  python3 customers/packet-observation/check.py
```

A match covers configuration only. Verify agent rollout on every node,
then correlate the customer's tagged requests with Cilium trace and drop
notifications, the receiving service and the private observation sink.
Log gaps and CPU loss notices separately. Never substitute the ten-minute
public summary for this stream. Disabling aggregation can increase data-plane
CPU and buffer pressure. Restore the previous configuration through the
same release path if the customer budget is exceeded or forwarding degrades.

## Existing native installations

For a customer-owned Cilium ConfigMap, use the customer installation's
`installer/release/stage_customer_upgrade.py --packet-notifications` with
this directory's reviewed `values.yaml` as the manifest and a fresh record.
A policy-only result adds just the scalar pointer. Commit that revision with
the native installer and refresh the baseline and receipt before staging
the aggregation-only revision. Review each plan digest independently.
Never use the suspended legacy writer. An applied ConfigMap does not prove
the agent has loaded it. Check the running agents before claiming coverage.
