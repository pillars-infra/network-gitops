# Existing native customer recovery

Use only after the customer explicitly authorizes native delivery and the original
writers have completed their handoff. Preserve private artifacts and checkpoints.
Customer UIDs, credentials, topology and rendered units stay in private custody.

## Discover the installed customer

On the existing customer execution host, run `python3 discover.py` from
this directory with read access to the protected installation. It reads
the effective systemd command without invoking it, compares the recipe,
catalog, target, installation record UID and plan with the latest receipt,
and checks the timer. A running job does not count as a completed apply.
An inactive timer, incomplete receipt or mismatch gives a nonzero exit.

Use `--local-paths` only at the private operator console to locate the
installer, config, recipe, catalog and receipt. Never paste this output in
issues. To check the active installation record as well, pipe the authorized
customer's JSON read of ConfigMap `kube-system/pillars-network-installation`
to `discover.py --record-stdin`. A local match alone says nothing about the
live record or packet delivery. No kubeconfig, tokens or commands are printed.

## Recovery

For an existing worker whose active CRI CNI configuration already selects Cilium
but has lost its Cilium DaemonSet selector label, first verify the CRI's actual
configuration directory, absence of another active primary CNI, kernel/BPF and
cgroup prerequisites, existing CiliumNode identity and compatible pool capacity.
Apply `cilium-primary-label.patch.json` to that exact Node only after adding
UID and resourceVersion tests to the private patch. Use server-side dry-run,
then read back the label and wait for the existing native-owned DaemonSet to
restore its agent. Verify a real Pod sandbox, allocated address, cross-node
service/DNS and external traffic. Preserve the prior label state for a bounded
rollback if enrollment fails. This does not authorize changing a foreign CNI,
Node identity, pool ranges, kube-proxy mode or unrelated scheduling labels.

For the existing `advanced-fabric-controller` Deployment, append the two pointers
in `controller-memory-policy.json` to its recipe resource's approved pointers.
Keep every document and other recipe field unchanged. Plan and install this
policy-only amendment with the existing native engine and reviewed plan digest.
After it commits, use it as the baseline and apply `controller-memory.patch.json`
to that Deployment document. Plan and install the value upgrade separately.
Retain the previous recipe and catalog for explicit native rollback. Do not edit
the installation record to grant authority or force conflicting fields.

Use the existing customer-owned systemd timer primitive for ongoing replay.
Render the service template with verified absolute local paths and the successful
plan digest. Keep its configuration, artifacts and binary root-owned and read-only
to the unit. Only the checkpoint and receipt directories are writable. Validate
the rendered units with `systemd-analyze verify` before enabling the timer.
Reconcile finishes before the next five-minute interval starts; the existing
cluster Lease and native state lock also remain mandatory. A changed recipe
requires a newly reviewed digest and corresponding unit update.

Read back the committed recipe, verify all owned workloads and inspect the actual
customer CLI/API paths. Native delivery, timer activation and Kubernetes Ready
are separate evidence; none establishes consumer traffic on its own.
