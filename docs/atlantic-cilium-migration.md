# Atlantic: flannel → Cilium migration runbook

Status: **maintenance-managed Cilium configuration.** This source is not automatically
reconciled by the customer installer. A merge is not runtime adoption. Every CNI
change needs the gates below and an explicit maintenance rollout; retain the
last working artifact until real proxy consumers pass acceptance.

## Why

Atlantic (`re8ch-atlantic`) runs k3s' embedded flannel (`wireguard-native`). Pillars
clusters are meant to run the product's Cilium foundation, and Hubble flow data is
needed for the public network view. Atlantic was installed through the installer's
`customer` profile, which neither installs Cilium nor runs the CNI guard
(`installer/src/cni_guard.rs` is only called on the foundation/management/edge path),
so the gap went unnoticed. That product gap is tracked separately.

## What changes

| | before | after |
|---|---|---|
| CNI | k3s flannel, WireGuard backend | Cilium (`clusters/re8ch-atlantic/cilium-values.yaml`), VXLAN tunnel inside WireGuard |
| Pod CIDRs | k3s node podCIDRs in the cluster CIDR | unchanged (`ipam: kubernetes`) |
| Service proxy | k3s kube-proxy | unchanged |
| Flow visibility | none | Hubble + Hubble Relay (`kube-system/hubble-relay`) |

Cilium build is identical to re8ch (same vendored chart and image digests);
`tests/test_atlantic_cilium.py` renders the chart and enforces this.

## Impact

Every non-hostNetwork pod gets a new network namespace. Expected interruption of
pod-network traffic (mail, edge DaemonSets that are not hostNetwork, CoreDNS) is
about 5–15 minutes. hostNetwork workloads keep running but lose in-cluster DNS
until CoreDNS is back.

## Pre-flight (read-only, any time before the window)

1. **Node-to-node reachability on the Cilium WireGuard port (UDP 51871) using each
   node's Kubernetes InternalIP.** Flannel today reaches peers through
   `flannel.alpha.coreos.com/public-ip`; Cilium uses the InternalIP. Any node whose
   InternalIP differs from its flannel public IP must prove the InternalIP is reachable
   from every other node, otherwise change that node's k3s `--node-ip` first (separate
   change) or keep it out of the first wave. Also open UDP 51871 in host/provider firewalls.
2. Kernel has WireGuard (`modprobe wireguard`), BPF fs mountable — all nodes run a
   7.x kernel.
3. On **every node**, inspect `k3s crictl info`, including `config.cni.confDir`,
   `config.cni.binDirs` (or `binDir`) and `cniconfig.Networks`. The effective paths
   must equal `cni.confPath`/`cni.binPath` in the values file. A generated
   `config.toml` with no CNI section uses containerd defaults, not K3s data paths.
   Run `python3 operations/releases/atlantic_cni_preflight.py` on every node.
   Fail the release on any mismatch or missing/dangling portmap executable.
   For an initial bootstrap, provision the node's installed K3s CNI multicall
   binary as portmap in the effective binary directory before starting cutover.
   Do not enable kube-proxy replacement as an incidental HostPort repair.
4. Require the exact reviewed main commit to pass `validate`. Render once with
   the locked Helm version and vendored chart, record the source revision and
   manifest checksum, and retain that same artifact for dry-run, apply and
   rollback. Never rebuild between preflight and delivery. From an operator machine:
   ```
   helm template cilium charts/cilium-1.21.0-dev.tgz -n kube-system \
     -f clusters/re8ch-atlantic/cilium-values.yaml --include-crds > /tmp/atlantic-cilium.yaml
   kubectl --context atlantic apply --server-side --field-manager=atlantic-cilium --dry-run=server -f /tmp/atlantic-cilium.yaml
   ```
5. Baseline: `kubectl get pods -A -o wide`, mail SMTP/IMAP probe, edge endpoint probes.
6. Pre-pull images on every node (`crictl pull <digest>` for agent, operator, relay,
   certgen) so the outage does not include image download.

## Cutover (in the window)

1. Pause the installer timer on the control plane so it does not report mid-change:
   `systemctl stop pillars-network-reconcile.timer`.
2. Control plane: add `--flannel-backend=none --disable-network-policy` to the k3s
   server flags (replacing `--flannel-backend wireguard-native`), `systemctl restart k3s`.
3. Apply Cilium: `kubectl apply --server-side --field-manager=atlantic-cilium -f /tmp/atlantic-cilium.yaml`.
4. Each agent node, one at a time: `systemctl restart k3s-agent`, then
   `ip link del flannel-wg 2>/dev/null; rm -f <confPath>/10-flannel.conflist`.
   Wait for its `cilium` pod Ready before the next node.
5. Restart all non-hostNetwork pods so they get Cilium endpoints:
   `kubectl get pods -A -o json | jq -r '.items[]|select(.spec.hostNetwork!=true)|"\(.metadata.namespace) \(.metadata.name)"' | xargs -n2 sh -c 'kubectl delete pod -n $0 $1 --wait=false'`
   (CoreDNS first.)
6. Do not resume the installer timer or declare the release successful until
   the installed-state gates and real consumer acceptance below pass. On failure,
   stop the rollout and restore the last working CNI artifact before continuing.
   Re-enable the installer timer only after those gates pass and confirm its next
   run is `applied`. The customer installer does not reconcile this Cilium source.

## Verification (required release gates)

- On every node run `python3 operations/releases/atlantic_cni_preflight.py --installed`.
  This verifies the effective paths, executable plugin, on-disk ordered chain,
  port mapping capability and the chain actually loaded by containerd. A Ready
  agent or a newly written file is insufficient.
- Inspect every non-hostNetwork workload declaring `hostPort`. Recreate its pods
  only after that node passes the installed CNI gate. Verify the TCP and UDP
  mappings against the **current sandbox identity**, not just its IP (an old IP
  can already belong to a different pod). Inspect both nft and legacy tables
  where present. Retain a private backup, then remove only proven retired CNI
  mapping references; never flush shared NAT or firewall tables.
- From an independent client probe the existing public proxy and edge listeners.
  `--probe HOST:TCP_PORT` can gate TCP establishment; it does not prove TLS,
  authentication, UDP forwarding or routed internet access.
- On the real consumer reconnect its existing profile, require a successful
  external HTTPS request and verify its selected proxy/egress. Test UDP with the
  actual configured protocol. An automatic fallback or VPN "Connected" alone
  must not pass acceptance. Preserve credentials and raw runtime evidence privately.

- `cilium` DaemonSet desired = ready on all nodes; `cilium-operator`, `hubble-relay` Ready.
- `kubectl -n kube-system exec ds/cilium -- cilium-dbg status` shows Encryption: Wireguard,
  all nodes in `cilium-dbg node list`, `cilium-health status` all reachable.
- Cross-node pod-to-pod and pod-to-Service traffic, DNS from a pod.
- Mail SMTP/IMAP probe and edge endpoint probes match the baseline.
- `hubble observe --server <relay> --last 20` returns flows from more than one node.

## Updating Cilium after migration

Use the same gates for every later chart, image, node/runtime or CNI-path change.
Keep `kubeProxyReplacement=false` paired with `cni.chainingMode=portmap` and the
portmap installation init container. CI renders the actual vendored chart and
rejects missing HostPort support, wrong mounts and unpinned init images. Its init
script is exercised against missing, installed and dangling plugin cases.
Roll at most one Cilium agent at a time. Keep management access independent of
the consumer proxy. Stop on the first failed node or consumer gate.

For an existing Cilium deployment, roll back to the **last working Cilium
artifact**, then repeat installed-state and consumer gates. Reverting to the
pre-repair values would remove HostPort support again. The flannel reversal below
is reserved for a full migration rollback.

## Full migration rollback (≈10 minutes, no data loss)

1. `kubectl delete -f /tmp/atlantic-cilium.yaml`.
2. On every node: remove `<confPath>/05-cilium.conflist`, `ip link del cilium_vxlan; ip link del cilium_wg0`
   (or reboot the node).
3. Restore `--flannel-backend wireguard-native` and drop `--disable-network-policy` on the
   server; `systemctl restart k3s`, then `systemctl restart k3s-agent` on each agent.
4. Restart non-hostNetwork pods as in cutover step 5.
