"""A Deployment pinned to one node must survive that node becoming unreachable.

Kubernetes evicts Pods from an unreachable node after 300 seconds by default.
With spec.nodeName the replacement lands on the same dead node, so a new stuck
Pod appears every few minutes until the node returns.

Only natively authored releases are checked: Helm-rendered objects take their
tolerations from the upstream chart.
"""
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]
REQUIRED = {"node.kubernetes.io/not-ready", "node.kubernetes.io/unreachable"}


def pinned_deployments():
    for path in sorted((ROOT / "releases").glob("networking-native-*/resources.yaml")):
        for doc in yaml.safe_load_all(path.read_text()):
            if doc and doc.get("kind") == "Deployment" and doc["spec"]["template"]["spec"].get("nodeName"):
                yield pytest.param(doc, id=f"{path.parent.name}:{doc['metadata']['name']}")


def tolerates_forever(pod, key):
    return any(
        item.get("operator") == "Exists"
        and item.get("key") in (None, key)
        and item.get("effect") in (None, "NoExecute")
        and "tolerationSeconds" not in item
        for item in pod.get("tolerations", [])
    )


@pytest.mark.parametrize("deployment", list(pinned_deployments()))
def test_pinned_deployment_is_not_evicted_from_its_only_node(deployment):
    pod = deployment["spec"]["template"]["spec"]
    assert not {key for key in REQUIRED if not tolerates_forever(pod, key)}
