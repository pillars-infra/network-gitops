"""Public HTTPS hairpin access must not grant general private-network egress."""
from pathlib import Path

import yaml
import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("release", [
    "networking-native-atlantic-mihomo-global-exit",
    "networking-native-atlantic-personal-access",
])
def test_exit_can_reach_only_the_post_dnat_public_tls_receiver(release):
    objects = list(yaml.safe_load_all((ROOT / "releases" / release / "resources.yaml").read_text()))
    policy = next(o for o in objects if o and o["kind"] == "NetworkPolicy")
    private_peers = [
        (peer, rule["ports"])
        for rule in policy["spec"]["egress"]
        for peer in rule["to"]
        if peer.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name") == "among-clusters"
    ]
    assert len(private_peers) == 1
    peer, ports = private_peers[0]
    assert peer["podSelector"] == {"matchLabels": {"app.kubernetes.io/name": "among-clusters-edge"}}
    assert ports == [{"port": 8444, "protocol": "TCP"}]
    external = [p["ipBlock"] for r in policy["spec"]["egress"] for p in r["to"] if "ipBlock" in p]
    if release == "networking-native-atlantic-personal-access":
        assert external == []
        assert all("namespaceSelector" in p or p.get("podSelector", {}).get("matchLabels")
                   for r in policy["spec"]["egress"] for p in r["to"])
        return
    assert len(external) == 1
    assert external[0]["cidr"] == "0.0.0.0/0"
    assert {"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8"} <= set(external[0]["except"])
