"""Cilium metrics stay on internal addresses and in their own bounded release."""
import ipaddress
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_listeners_bind_one_internal_address_per_node():
    objects = list(yaml.safe_load_all((ROOT / "clusters/re8ch/cilium-metrics.yaml").read_text()))
    addresses = set()
    for item in objects:
        node = item["spec"]["nodeSelector"]["matchLabels"]["kubernetes.io/hostname"]
        assert item["metadata"]["name"] == f"cilium-metrics-{node}"
        defaults = item["spec"]["defaults"]
        assert set(defaults) == {"prometheus-serve-addr", "hubble-metrics-server", "hubble-metrics"}
        agent, agent_port = defaults["prometheus-serve-addr"].split(":")
        hubble, hubble_port = defaults["hubble-metrics-server"].split(":")
        assert agent == hubble and (agent_port, hubble_port) == ("9962", "9965")
        assert ipaddress.ip_address(agent) in ipaddress.ip_network("10.250.0.0/24")
        addresses.add(agent)
    assert len(addresses) == len(objects)


def test_release_contains_only_the_metrics_node_configs():
    contract = yaml.safe_load((ROOT / "contracts/networking-native-cilium-metrics.yaml").read_text())
    assert contract["spec"]["authorization"]["resources"] == ["cilium.io/CiliumNodeConfig"]
    assert all(name.startswith("cilium-metrics-") for name in contract["spec"]["authorization"]["objectNames"])
