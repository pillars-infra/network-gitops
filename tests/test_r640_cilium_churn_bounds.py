"""Keep R640 churn mitigations explicit and scoped to their owning plane."""
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_agent_reserves_cpu_and_avoids_generated_job_identities_and_ads():
    release = yaml.safe_load((ROOT / "clusters/re8ch/cilium-release.yaml").read_text())
    values = release["spec"]["values"]

    assert values["resources"] == {
        "requests": {"cpu": "500m"},
        "limits": {"cpu": "4"},
    }
    assert values["labels"] == r"!batch\.kubernetes\.io/job-name$ !job-name$"
    assert values["envoy"]["xdsMode"] == "split"
    assert values["updateStrategy"]["rollingUpdate"]["maxUnavailable"] == 3
    assert "eventQueueSize" not in values["hubble"]


def test_hubble_queue_is_scoped_to_r640_node_config():
    node_config = yaml.safe_load(
        (ROOT / "clusters/re8ch/r640-cilium-datapath.yaml").read_text()
    )

    assert node_config["spec"]["nodeSelector"] == {
        "matchLabels": {"kubernetes.io/hostname": "r640"}
    }
    assert node_config["spec"]["defaults"]["hubble-event-queue-size"] == "32768"
