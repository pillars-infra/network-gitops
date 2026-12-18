from pathlib import Path
import runpy

import pytest

profile = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                             "customers/packet-observation/re8ch_live.py"))


def test_reject_unlocked_chart(tmp_path):
    chart = tmp_path / "chart.tgz"
    chart.write_bytes(b"unknown")
    with pytest.raises(ValueError, match="rc.19"):
        profile["render"](chart, ["worker"])


def test_no_container_filter_or_sampling(monkeypatch, tmp_path):
    import hashlib
    import json

    chart = tmp_path / "chart.tgz"
    chart.write_bytes(b"fixture")
    render = profile["render"]
    monkeypatch.setitem(render.__globals__, "CHART", hashlib.sha256(chart.read_bytes()).hexdigest())
    containers = [{"name": name, "args": ["unchanged"]} for name in
                  ["monitor-source", "live-events", "agent"]]
    agent = {"kind": "DaemonSet", "metadata": {"name": "advanced-fabric-agent"},
             "spec": {"template": {"spec": {"containers": containers, "volumes": []}}}}
    docs = [agent, {"kind": "ConfigMap", "data": {"live_events.py": "source"}}]
    monkeypatch.setattr("subprocess.check_output", lambda _: "\n---\n".join(map(json.dumps, docs)))
    cm, ds = render(chart, ["worker"])
    pod = ds["spec"]["template"]["spec"]
    assert cm["data"]["live_events.py"] == "source"
    assert [c["args"] for c in pod["containers"]] == [["unchanged"], ["unchanged"]]
    assert not pod["automountServiceAccountToken"]


def test_atlantic_requires_separate_writer(monkeypatch, tmp_path):
    import hashlib
    import json

    chart = tmp_path / "chart"
    chart.write_bytes(b"fixture")
    render = profile["render"]
    monkeypatch.setitem(render.__globals__, "CHART", hashlib.sha256(chart.read_bytes()).hexdigest())

    def helm(args):
        assert "advancedFabric.liveEvents.cluster=atlantic" in args
        assert "advancedFabric.liveEvents.otlpLogs=" + profile["ATLANTIC"] in args
        assert not any("vmImport" in a or ".svc:" in a for a in args)
        pod = {"containers": [{"name": "monitor-source"}, {"name": "live-events", "env": []}], "volumes": []}
        docs = [{"kind": "DaemonSet", "metadata": {"name": "advanced-fabric-agent"},
                 "spec": {"template": {"spec": pod}}},
                {"kind": "ConfigMap", "data": {"live_events.py": "fixture"}}]
        return "\n---\n".join(map(json.dumps, docs))

    monkeypatch.setattr("subprocess.check_output", helm)
    _, ds = render(chart, ["worker"], "atlantic")
    source, exporter = ds["spec"]["template"]["spec"]["containers"]
    assert "env" not in source
    assert exporter["env"] == [{"name": "OTLP_TOKEN", "valueFrom": {
        "secretKeyRef": {"name": "fabric-api-atlantic-otlp-writer", "key": "token"}}}]
