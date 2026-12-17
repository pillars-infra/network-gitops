import hashlib
import json
from pathlib import Path
import runpy
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "customers/packet-observation"
check = runpy.run_path(str(PROFILE / "check.py"))["mismatches"]


@pytest.mark.parametrize(
    "source", ["re8ch/cilium-release.yaml", "re8ch-atlantic/cilium-values.yaml"]
)
def test_pinned_render(source):
    lock = json.loads((ROOT / "operations/releases/helm-lock.json").read_text())
    chart = lock["releases"]["cilium"]["chart"]
    archive = ROOT / chart["path"]
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == chart["sha256"]
    values = yaml.safe_load((ROOT / "clusters" / source).read_text())
    if values.get("kind") == "HelmRelease":
        values = values["spec"]["values"]
    overlay = PROFILE / "values.yaml"
    assert yaml.safe_load(overlay.read_text()) == {
        "bpf": {"monitorAggregation": "none"}
    }
    rendered = subprocess.check_output(
        [
            "helm",
            "template",
            "cilium",
            str(archive),
            "-n",
            "kube-system",
            "-f",
            "-",
            "-f",
            str(overlay),
        ],
        input=json.dumps(values),
        text=True,
    )
    (cm,) = (
        doc
        for doc in yaml.safe_load_all(rendered)
        if doc
        and doc["kind"] == "ConfigMap"
        and doc["metadata"]["name"] == "cilium-config"
    )
    assert check(cm) == []
    for field in (
        "monitor-aggregation",
        "bpf-events-drop-enabled",
        "bpf-events-trace-enabled",
        "enable-hubble",
    ):
        assert check(
            {
                **cm,
                "data": {
                    **cm["data"],
                    field: "medium" if field == "monitor-aggregation" else "false",
                },
            }
        ) == [field]
        assert check(
            {**cm, "data": {k: v for k, v in cm["data"].items() if k != field}}
        ) == [field]
    assert check({**cm, "metadata": {}}) == ["target"]
