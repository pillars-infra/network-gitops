# Packet notification preflight

The optional values file disables Cilium monitor aggregation. It is not part
of either active release. Review it against each customer's pinned inputs.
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
