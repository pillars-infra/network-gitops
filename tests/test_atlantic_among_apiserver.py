"""Atlantic among-clusters must reach the Kubernetes API independent of how the CNI
classifies node addresses (ipBlock does not select cluster nodes under Cilium)."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "releases/networking-native-atlantic-among-clusters/resources.yaml"


def policies():
    return {d["metadata"]["name"]: d for d in yaml.safe_load_all(RELEASE.read_text())
            if d and d["kind"] == "NetworkPolicy"}


def test_agent_and_gateway_reach_apiserver_by_port_not_node_ipblock():
    for name in ["among-clusters-agent", "among-clusters-gateway"]:
        egress = policies()[name]["spec"]["egress"]
        assert {"ports": [{"protocol": "TCP", "port": 6443}]} in egress, name
        for rule in egress:
            if {"protocol": "TCP", "port": 6443} in rule.get("ports", []):
                assert "to" not in rule, f"{name}: apiserver rule must not depend on an ipBlock peer"
