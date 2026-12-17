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
