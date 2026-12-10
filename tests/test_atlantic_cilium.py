"""Atlantic Cilium: render the vendored chart with Atlantic values and pin the invariants
that make the flannel -> Cilium swap safe (see docs/atlantic-cilium-migration.md)."""
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
VALUES = ROOT / "clusters/re8ch-atlantic/cilium-values.yaml"
RE8CH = ROOT / "clusters/re8ch/cilium-release.yaml"
LOCK = json.loads((ROOT / "operations/releases/helm-lock.json").read_text())["releases"]["cilium"]
# k3s server flags on the Atlantic control plane (--cluster-cidr); every node podCIDR is inside it.
ATLANTIC_CLUSTER_CIDR = "10.72.0.0/16"


def values():
    return yaml.safe_load(VALUES.read_text())


def test_reuses_k3s_pod_cidrs_and_keeps_wire_encryption():
    v = values()
    assert v["ipam"]["mode"] == "kubernetes"
    assert v["k8s"]["requireIPv4PodCIDR"] is True
    assert v["ipv4NativeRoutingCIDR"] == ATLANTIC_CLUSTER_CIDR
    assert v["routingMode"] == "tunnel"
    assert v["encryption"] == {"enabled": True, "type": "wireguard"}
    assert v["kubeProxyReplacement"] == "false"
    # k3s with --flannel-backend=none leaves containerd on the upstream CNI dirs.
    assert (v["cni"]["confPath"], v["cni"]["binPath"]) == ("/etc/cni/net.d", "/opt/cni/bin")
    # Atlantic workloads publish hostPorts (proxy, edge 443); without KPR only portmap serves them.
    assert v["cni"]["chainingMode"] == "portmap"


def test_hubble_relay_enabled_without_rendered_secrets():
    v = values()
    assert v["hubble"]["enabled"] is True
    assert v["hubble"]["relay"]["enabled"] is True
    assert v["hubble"]["tls"]["auto"]["method"] == "cronJob"


def test_same_cilium_build_as_re8ch():
    r = yaml.safe_load(RE8CH.read_text())["spec"]["values"]
    v = values()
    assert v["image"]["digest"] == r["image"]["digest"]
    assert v["operator"]["image"]["genericDigest"] == r["operator"]["image"]["genericDigest"]
    assert v["hubble"]["relay"]["image"]["digest"] == r["hubble"]["relay"]["image"]["digest"]
    assert v["cluster"]["name"] != "default"


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed")
def test_render(tmp_path):
    chart = ROOT / LOCK["chart"]["path"]
    assert hashlib.sha256(chart.read_bytes()).hexdigest() == LOCK["chart"]["sha256"]
    out = subprocess.run(
        ["helm", "template", "cilium", str(chart), "--namespace", "kube-system", "--values", str(VALUES)],
        check=True, capture_output=True, text=True,
    ).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    kinds = {(d["kind"], d["metadata"]["name"]) for d in docs}
    assert ("DaemonSet", "cilium") in kinds
    assert ("Deployment", "cilium-operator") in kinds
    assert ("Deployment", "hubble-relay") in kinds
    assert not [d for d in docs if d["kind"] == "Secret" and d.get("data")], "TLS material must not be rendered"
    cfg = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "cilium-config")["data"]
    assert cfg["enable-hubble"] == "true"
    assert cfg["enable-wireguard"] == "true"
    assert cfg["ipam"] == "kubernetes"
    assert cfg["routing-mode"] == "tunnel"
    assert cfg["cluster-name"] == "re8ch-atlantic"
    assert cfg["cni-chaining-mode"] == "portmap"
    for d in docs:
        for c in d.get("spec", {}).get("template", {}).get("spec", {}).get("containers", []):
            assert "@sha256:" in c["image"], f"{d['metadata']['name']}/{c['name']} image not digest-pinned"
