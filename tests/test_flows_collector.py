import importlib.util, ipaddress, json, os, stat
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOWS = [
    {"time": "2026-12-11T13:20:53.063Z", "IP": {"source": "20.205.243.168", "destination": "10.68.1.5"}, "is_reply": True, "l4": {"TCP": {"source_port": 443, "destination_port": 53770}}},
    {"time": "2026-12-11T13:20:54.063Z", "IP": {"source": "8.8.4.4", "destination": "10.68.1.6"}, "l4": {"TCP": {"destination_port": 443}}},
    {"time": "2026-12-11T13:20:55.063Z", "IP": {"source": "10.68.1.6", "destination": "1.1.1.1"}, "l4": {"UDP": {"destination_port": 53}}},
    {"time": "2026-12-11T13:20:56.063Z", "IP": {"source": "10.68.1.6", "destination": "10.42.7.3"}, "l4": {"TCP": {"destination_port": 6443}}},
    {"time": "2026-12-11T13:20:57.063Z", "IP": {"source": "10.68.1.6", "destination": "10.68.1.7"}, "l4": {"TCP": {"destination_port": 80}}},
]


def test_collector_directions_and_multipool(tmp_path, monkeypatch):
    fake = tmp_path / "hubble"
    fake.write_text("#!/bin/sh\ncat <<'J'\n" + "\n".join(json.dumps({"flow": f}) for f in FLOWS) + "\nJ\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "x")
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "1")
    spec = importlib.util.spec_from_file_location("collector", ROOT / "customers/access/flows/collector.py")
    c = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(c)
    nodes = {"items": [{"metadata": {"name": "a", "labels": {c.REGION_LABEL: "cn-hunan"}}},
                       {"metadata": {"name": "b", "labels": {c.REGION_LABEL: "cn-shanghai"}}}]}
    cns = {"items": [{"metadata": {"name": "a"}, "spec": {"ipam": {"podCIDRs": ["10.42.6.0/24"], "pools": {"allocated": [{"cidrs": ["10.68.1.0/24"]}]}}}},
                     {"metadata": {"name": "b"}, "spec": {"ipam": {"podCIDRs": ["10.42.7.0/24"]}}}]}
    written = {}

    def kube(method, path, body=None):
        if method == "PATCH":
            written.update(json.loads(body["data"]["flows.json"]))
            return {}
        return nodes if path.endswith("/nodes") else cns

    monkeypatch.setattr(c, "kube", kube)
    monkeypatch.setattr(c, "country_reader", lambda: None)
    c.main()
    events = written["events"]
    assert {(e.get("ext"), e.get("d"), e["k"]) for e in events if "ext" in e} == {
        ("20.205.243.0/24", "out", "https"), ("8.8.4.0/24", "in", "https"), ("1.1.1.0/24", "out", "dns")}
    assert [e for e in events if "f" in e] == [{"t": "2026-12-11T13:20:56.063Z", "k": "control", "v": "", "f": "cn-hunan", "to": "cn-shanghai"}]
