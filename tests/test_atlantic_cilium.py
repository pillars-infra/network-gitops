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
    assert cfg['cni-chaining-mode'] == 'portmap'
    ds = next(d for d in docs if d['kind'] == 'DaemonSet' and d['metadata']['name'] == 'cilium')
    pod = ds['spec']['template']['spec']
    volumes = {v['name']: v for v in pod['volumes']}
    assert volumes['etc-cni-netd']['hostPath']['path'] == values()['cni']['confPath']
    assert volumes['cni-path']['hostPath']['path'] == values()['cni']['binPath']
    init = next(c for c in pod['initContainers'] if c['name'] == 'install-hostport-plugin')
    assert init['image'] == values()['extraInitContainers'][0]['image']
    for mount in init['volumeMounts']:
        assert mount['name'] in volumes
    for d in docs:
        for c in d.get("spec", {}).get("template", {}).get("spec", {}).get("containers", []) + d.get("spec", {}).get("template", {}).get("spec", {}).get("initContainers", []):
            assert "@sha256:" in c["image"], f"{d['metadata']['name']}/{c['name']} image not digest-pinned"


def test_effective_runtime_paths_and_hostport_dependencies():
    v = values()
    assert v['cni']['confPath'] == '/etc/cni/net.d'
    assert v['cni']['binPath'] == '/opt/cni/bin'
    assert v['cni']['chainingMode'] == 'portmap'
    init = next(c for c in v['extraInitContainers'] if c['name'] == 'install-hostport-plugin')
    assert init['image'].endswith('@' + v['image']['digest'])
    assert '/k3s-bin/cni' in init['command'][2]
    assert 'test -x /opt-cni/portmap' in init['command'][2]


def test_portmap_init_is_idempotent_and_repairs_dangling_link(tmp_path):
    """Exercise the actual init script for absent, existing and dangling plugins."""
    v = values()
    command = next(c for c in v['extraInitContainers']
                   if c['name'] == 'install-hostport-plugin')['command'][2]
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    source.mkdir(); target.mkdir()
    binary = source / 'cni'
    binary.write_text('#!/bin/sh\nexit 0\n'); binary.chmod(0o755)
    command = command.replace('/k3s-bin', str(source)).replace('/opt-cni', str(target))
    for state in ['absent', 'existing', 'dangling']:
        plugin = target / 'portmap'
        if state == 'dangling':
            plugin.unlink(); plugin.symlink_to(tmp_path / 'removed-k3s-version')
        subprocess.run(['/bin/sh', '-ec', command], check=True)
        assert plugin.read_bytes() == binary.read_bytes()
        assert plugin.stat().st_mode & 0o111


def test_gate_rejects_wrong_effective_paths_missing_plugin_and_unloaded_chain(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location('atlantic_gate', ROOT / 'operations/releases/atlantic_cni_preflight.py')
    gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)
    conf = tmp_path / 'conf'; bins = tmp_path / 'bin'
    conf.mkdir(); bins.mkdir()
    info = {'config': {'cni': {'confDir': str(conf), 'binDirs': [str(bins)]}}}
    with pytest.raises(ValueError, match='paths differ'):
        gate.validate_runtime(info, '/wrong', str(bins))
    with pytest.raises(ValueError, match='missing or dangling'):
        gate.validate_runtime(info, str(conf), str(bins))
    plugin = bins / 'portmap'; plugin.symlink_to(tmp_path / 'deleted-version')
    with pytest.raises(ValueError, match='missing or dangling'):
        gate.validate_runtime(info, str(conf), str(bins))
    plugin.unlink(); plugin.write_text('#!/bin/sh\n'); plugin.chmod(0o755)
    chain = {'plugins': [{'type': 'cilium-cni'}, {'type': 'portmap', 'capabilities': {'portMappings': True}}]}
    (conf / '05-cilium.conflist').write_text(json.dumps(chain))
    with pytest.raises(ValueError, match='has not loaded'):
        gate.validate_runtime(info, str(conf), str(bins), installed=True)
    info['cniconfig'] = {'Networks': [{'Config': {'Plugins': [{'Network': {'type': 'portmap'}}]}}]}
    gate.validate_runtime(info, str(conf), str(bins), installed=True)
    chain['plugins'][1]['capabilities']['portMappings'] = False
    (conf / '05-cilium.conflist').write_text(json.dumps(chain))
    with pytest.raises(ValueError, match='capability is disabled'):
        gate.validate_runtime(info, str(conf), str(bins), installed=True)
