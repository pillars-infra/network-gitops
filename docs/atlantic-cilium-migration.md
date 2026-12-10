# Atlantic: flannel → Cilium migration runbook

Status: **executed 2026-12-10** (about 30 minutes; all checks passed, no rollback). Lessons are folded into the steps below.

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
3. CNI paths: while flannel is on, k3s' containerd uses its own data dir for CNI; once the
   server runs `--flannel-backend=none`, k3s regenerates containerd's `config.toml` without
   `conf_dir`/`bin_dir`, and containerd uses `/etc/cni/net.d` and `/opt/cni/bin`. The values
   file targets those defaults. Do not validate against the pre-cutover `config.toml`.
   Also check that no node binds its InternalIP only on `lo`: Cilium cannot pick a
   direct-routing device for it (fix the node's k3s `node-ip` first).
4. Render and server-side dry-run from an operator machine:
   ```
   helm template cilium charts/cilium-1.21.0-dev.tgz -n kube-system \
     -f clusters/re8ch-atlantic/cilium-values.yaml --include-crds > /tmp/atlantic-cilium.yaml
   kubectl --context atlantic apply --server-side --field-manager=atlantic-cilium --dry-run=server -f /tmp/atlantic-cilium.yaml
   ```
5. hostPorts: list Pods with `hostPort` (`kubectl get pods -A -o json | jq ...`). Without
   kube-proxy replacement Cilium serves them only through `cni.chainingMode: portmap`, which
   needs a `portmap` binary in `/opt/cni/bin` on every node (link it from
   `/var/lib/rancher/k3s/data/cni/portmap`). Missing this silently broke the personal-access
   proxy and edge 443 after the 2026-12-10 cutover.
6. Baseline: `kubectl get pods -A -o wide`, mail SMTP/IMAP probe, edge endpoint probes.
7. Pre-pull images on every node (`crictl pull <digest>` for agent, operator, relay,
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
6. Re-enable the installer timer and confirm its next run is `applied`.

## Verification (evidence for the PR / thread)

- `cilium` DaemonSet desired = ready on all nodes; `cilium-operator`, `hubble-relay` Ready.
- `kubectl -n kube-system exec ds/cilium -- cilium-dbg status` shows Encryption: Wireguard,
  all nodes in `cilium-dbg node list`, `cilium-health status` all reachable.
- Cross-node pod-to-pod and pod-to-Service traffic, DNS from a pod.
- Mail SMTP/IMAP probe and edge endpoint probes match the baseline.
- `hubble observe --server <relay> --last 20` returns flows from more than one node.
- Every hostPort listed in pre-flight step 5 answers from outside (`iptables -t nat -S | grep CNI-HOSTPORT` is non-empty).

## Rollback (≈10 minutes, no data loss)

1. `kubectl delete -f /tmp/atlantic-cilium.yaml`.
2. On every node: remove `/etc/cni/net.d/05-cilium.conflist` (and any copy under
   `/var/lib/rancher/k3s/agent/etc/cni/net.d`), `ip link del cilium_vxlan; ip link del cilium_wg0; ip link del cilium_host`
   (or reboot the node). Restore any node `node-ip` change from its `.bak-cilium` backup.
3. Restore `--flannel-backend wireguard-native` and drop `--disable-network-policy` on the
   server; `systemctl restart k3s`, then `systemctl restart k3s-agent` on each agent.
4. Restart non-hostNetwork pods as in cutover step 5.
