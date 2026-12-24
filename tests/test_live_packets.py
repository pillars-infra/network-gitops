import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1] / "customers/access"
T = "2026-12-25T00:00:00.123456789Z"


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "x")
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "1")
    monkeypatch.setenv("INTERVAL", "0.05")
    for name, path in (("collector", "flows/collector.py"), ("live", "live-packets/live.py")):
        spec = importlib.util.spec_from_file_location(name, ROOT / path)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
    label = module.collector.REGION_LABEL
    nodes = [{"metadata": {"name": n, "labels": {label: s}}} for n, s in (("a", "cn-hunan"), ("b", "cn-shanghai"))]
    cns = [{"metadata": {"name": n}, "spec": {"ipam": {"podCIDRs": [c]}}} for n, c in (("a", "10.1.0.0/24"), ("b", "10.2.0.0/24"))]
    monkeypatch.setattr(module.collector, "kube", lambda method, path: {"items": nodes if path.endswith("/nodes") else cns})
    return module


def flow(src, dst, node, point, reply=False, **extra):
    ports = {"source_port": 443, "destination_port": 5000} if reply else {"source_port": 5000, "destination_port": 443}
    return {"time": T, "verdict": "FORWARDED", "IP": {"source": src, "destination": dst}, "node_name": node,
            "trace_observation_point": point, "is_reply": reply, "l4": {"TCP": ports}, **extra}


def test_each_packet_counts_once_and_only_public_fields_leave(live):
    sites = live.Sites()
    see = lambda *a, **k: live.packet(flow(*a, **k), sites, lambda ip: "US")
    base = {"t": "2026-12-25T00:00:00.123Z", "k": "https"}
    # the same packet at three trace points on two nodes
    assert see("10.1.0.5", "10.2.0.6", "a", "TO_NETWORK") is None
    assert see("10.1.0.5", "10.2.0.6", "a", "TO_STACK") is None
    assert see("10.1.0.5", "10.2.0.6", "default/b", "TO_ENDPOINT", source={"pod_name": "secret"}) == {**base, "f": "cn-hunan", "to": "cn-shanghai"}
    # inside one site
    assert see("10.1.0.5", "10.1.0.6", "a", "TO_ENDPOINT") is None
    # internet: a call out, its answer, and a call in
    out = {**base, "to": "cn-hunan", "d": "out", "ext": "8.8.8.0/24", "cc": "US"}
    assert see("10.1.0.5", "8.8.8.8", "a", "TO_NETWORK") == out
    assert see("10.1.0.5", "8.8.8.8", "a", "TO_STACK") is None
    assert see("8.8.8.8", "10.1.0.5", "a", "TO_ENDPOINT", reply=True) == out
    assert see("8.8.8.8", "10.1.0.5", "a", "TO_ENDPOINT") == {**out, "d": "in"}
    # dropped packets, private or unknown remotes
    assert see("8.8.8.8", "10.1.0.5", "a", "TO_ENDPOINT", verdict="DROPPED") is None
    assert see("192.168.1.9", "10.1.0.5", "a", "TO_ENDPOINT") is None


def test_window_counts_all_but_samples_events(live):
    window = live.Window()
    for i in range(5000):
        window.add({"t": f"{i:05}", "k": "tcp", "f": "x", "to": "y"})
    batch = window.take()
    assert batch["routes"] == [{"f": "x", "to": "y", "k": "tcp", "n": 5000}]
    assert 20 <= len(batch["events"]) <= live.MAX_EVENTS
    assert int(batch["events"][-1]["t"]) > 4500  # spread over the whole second
    assert window.take()["routes"] == []


def test_follow_reports_when_hubble_is_gone(live, monkeypatch):
    lines = [json.dumps({"flow": flow("10.1.0.5", "10.2.0.6", "b", "TO_ENDPOINT")}), json.dumps({"lost_events": {"num_events_lost": "7"}}), "not json"]
    monkeypatch.setattr(live, "HUBBLE", [sys.executable, "-c", f"print({chr(10).join(lines)!r})"])
    window = live.Window()
    live.follow(window, live.Sites(), lambda ip: None)
    batch = window.take()
    assert (batch["ok"], batch["lost"], batch["routes"][0]["n"]) == (False, 7, 1)


def test_publisher_recovers_and_drops_what_is_no_longer_live(live, monkeypatch, tmp_path):
    seen, codes = [], iter([401])

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.headers["Authorization"], body))
            self.send_response(next(codes, 200))
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp_path / "token").write_text("t0\n")
    monkeypatch.setattr(live, "TOKEN", str(tmp_path / "token"))
    monkeypatch.setattr(live.time, "sleep", lambda s: window.add({"t": "2020-01-01T00:00:00.000Z", "k": "tcp", "f": "x", "to": "y"}))
    window = live.Window()
    live.publish_forever(window, live.Publisher(f"http://127.0.0.1:{server.server_port}/p"), stop=lambda: len(seen) >= 3)
    server.shutdown()
    assert seen[0][0] == "Bearer t0"
    assert [len(b["events"]) for _, b in seen] == [1, 0, 1]  # stale after the refusal, then normal again


def test_manifest_holds_no_secret_and_only_reads_topology():
    docs = {d["kind"]: d for d in yaml.safe_load_all((ROOT / "live-packets/live.yaml").read_text())}
    assert set(docs) == {"ServiceAccount", "ClusterRoleBinding", "Deployment"}
    assert docs["ClusterRoleBinding"]["roleRef"]["name"] == "pillars-network-flows"
    spec = docs["Deployment"]["spec"]
    assert spec["replicas"] == 1 and spec["strategy"]["type"] == "Recreate"
    volumes = {v["name"]: v for v in spec["template"]["spec"]["volumes"]}
    assert not any("secret" in v for v in volumes.values())
    token = volumes["identity"]["projected"]["sources"][0]["serviceAccountToken"]
    assert token["audience"] == "https://pilrs.org/api/public/live" and token["expirationSeconds"] <= 3600
