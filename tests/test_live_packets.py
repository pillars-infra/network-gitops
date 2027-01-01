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
    nodes = [{"metadata": {"name": n, "labels": {label: s, module.KIND_LABEL: e}}, "status": {"conditions": [{"type": "Ready", "status": r}]}}
             for n, s, e, r in (("a", "cn-hunan", "workstation", "True"), ("b", "cn-shanghai", "prod", "Unknown"), ("c", "cn-hunan", "datacenter", "True"))]
    cns = [{"metadata": {"name": n}, "spec": {"ipam": {"podCIDRs": [c]}, "addresses": [{"ip": i} for i in ips]}}
           for n, c, ips in (("a", "10.1.0.0/24", ["10.250.0.1"]), ("b", "10.2.0.0/24", ["10.250.0.2", "9.9.9.9"]), ("c", "10.3.0.0/24", ["10.250.0.3"]))]
    monkeypatch.setattr(module.collector, "kube", lambda method, path: {"items": nodes if path.endswith("/nodes") else cns})
    return module


def flow(src, dst, node, point, ports=(5000, 443), **extra):
    return {"time": T, "verdict": "FORWARDED", "IP": {"source": src, "destination": dst}, "node_name": node,
            "trace_observation_point": point, "l4": {"TCP": dict(zip(("source_port", "destination_port"), ports))}, **extra}


def test_each_packet_counts_once_and_only_public_fields_leave(live):
    sites = live.Sites()
    see = lambda *a, **k: live.packet(flow(*a, **k), sites, lambda ip: "US")
    base = {"t": "2026-12-25T00:00:00.123Z", "k": "https"}
    cross = {**base, "f": "cn-hunan", "to": "cn-shanghai", "a": "cn-hunan-home-1", "b": "cn-shanghai-cloud-1"}
    # one packet to a pod, as traced on the sender, a node in between, and the receiver
    for node, point in (("a", "FROM_ENDPOINT"), ("a", "TO_STACK"), ("a", "TO_NETWORK"), ("c", "FROM_NETWORK"), ("c", "TO_NETWORK"), ("b", "FROM_HOST")):
        assert see("10.1.0.5", "10.2.0.6", node, point) is None
    assert see("10.1.0.5", "10.2.0.6", "default/b", "TO_ENDPOINT", source={"pod_name": "secret"}) == cross
    assert see("10.1.0.5", "10.250.0.2", "b", "FROM_NETWORK") == cross  # to the node itself
    assert see("10.1.0.5", "10.1.0.6", "a", "TO_ENDPOINT") is None
    assert see("10.1.0.5", "10.3.0.6", "c", "TO_ENDPOINT") == {**base, "a": "cn-hunan-home-1", "b": "cn-hunan-server-1"}
    # internet: a call out before address translation, its answer, a visitor at the node's LAN address
    out = {**base, "to": "cn-hunan", "d": "out", "ext": "8.8.8.0/24", "cc": "US"}
    assert see("10.1.0.5", "8.8.8.8", "a", "TO_NETWORK") == out
    assert see("10.1.0.5", "8.8.8.8", "a", "TO_STACK") is None
    assert see("8.8.8.8", "10.1.0.5", "a", "FROM_NETWORK", (443, 5000)) == out
    assert see("8.8.8.8", "10.1.0.5", "a", "TO_ENDPOINT", (443, 5000)) is None
    assert see("8.8.8.8", "192.168.1.9", "a", "FROM_NETWORK", (50000, 10443)) == {**out, "d": "in"}
    assert see("192.168.1.9", "8.8.8.8", "a", "TO_NETWORK", (10443, 50000)) == {**out, "d": "in"}
    # the tunnel between our own nodes, dropped packets, private remotes
    assert see("9.9.9.9", "192.168.1.9", "a", "FROM_NETWORK") is None
    assert see("8.8.8.8", "10.1.0.5", "a", "FROM_NETWORK", verdict="DROPPED") is None
    assert see("192.168.1.1", "10.1.0.5", "a", "FROM_NETWORK") is None


def test_filters_leave_out_what_stays_on_one_machine(live):
    filters = live.Sites().filters()
    pods = [f for f in filters if f.get("destination_ip") == ["10.2.0.0/24"]]
    assert len(pods) == 1 and pods[0]["event_type"][0]["sub_type"] == 0 and pods[0]["node_name"] == ["b"]
    assert "10.1.0.0/24" in pods[0]["source_ip"] and "10.2.0.0/24" not in pods[0]["source_ip"]
    assert all("protocol" in f for f in filters if "source_label" in f or "destination_label" in f)
    assert "9.9.9.9" not in json.dumps(filters)


def test_metered_nodes_send_no_events(live, monkeypatch):
    monkeypatch.setattr(live, "WATCH", {"a", "c"})
    sites = live.Sites()
    see = lambda *a: live.packet(flow(*a), sites)
    # to the metered node: once, where the packet leaves
    assert see("10.1.0.5", "10.2.0.6", "a", "TO_STACK")["to"] == "cn-shanghai"
    assert see("10.250.0.1", "10.2.0.6", "a", "TO_NETWORK")["to"] == "cn-shanghai"
    for src, node, point in (("10.1.0.5", "a", "TO_NETWORK"), ("10.250.0.1", "c", "TO_NETWORK"), ("10.1.0.5", "b", "TO_ENDPOINT"), ("10.1.0.5", "a", "FROM_ENDPOINT")):
        assert see(src, "10.2.0.6", node, point) is None
    # from it: at the receiver, as everywhere
    assert see("10.2.0.6", "10.1.0.5", "a", "TO_ENDPOINT")["f"] == "cn-shanghai"
    filters = sites.filters()
    assert all(set(f["node_name"]) <= {"a", "c"} for f in filters)
    left = [f for f in filters if "10.2.0.0/24" in f.get("destination_ip", [])]
    assert [(f["event_type"][0]["sub_type"], f["source_ip"]) for f in left] == [(3, ["10.1.0.0/24"]), (3, ["10.1.0.0/24", "10.3.0.0/24"]), (11, ["10.250.0.1/32", "10.250.0.3/32"])]


def tcp(live, steps, second, src, dst, node, point, flags, ports=(5000, 443)):
    f = flow(src, dst, node, point, ports)
    f["l4"]["TCP"]["flags"] = {x: True for x in flags.split()}
    steps.add({**f, "l7": {"http": {}}, "time": f"2026-12-25T00:00:{second:09.6f}Z"})


@pytest.fixture
def steps(live, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(live.time, "monotonic", lambda: clock[0])
    made = live.Steps(live.Sites(), lambda ip: "US")
    made.clock = clock
    return made


def test_a_trip_is_one_connection_timed_on_the_home_machine(live, steps):
    see = lambda *a, **k: tcp(live, steps, *a, **k)
    see(1.5, "10.1.0.5", "10.3.0.6", "c", "TO_ENDPOINT", "SYN")  # the other machine's record may come first
    see(1.0, "10.1.0.5", "10.3.0.6", "a", "TO_STACK", "SYN")
    see(1.0042, "10.3.0.6", "10.1.0.5", "a", "TO_ENDPOINT", "SYN ACK", (443, 5000))
    see(1.0, "10.1.0.5", "10.2.0.6", "a", "TO_STACK", "SYN", (5001, 443))  # never answered
    see(1.0, "10.3.0.5", "10.2.0.6", "c", "TO_STACK", "SYN", (5002, 443))  # not from a home
    assert steps.take()["trips"] == []
    steps.clock[0] += 1.5
    assert steps.take()["trips"] == [{"t": "2026-12-25T00:00:01.000Z", "f": "cn-hunan-home-1", "to": "cn-hunan-server-1", "k": "https", "ms": 4.2, "got": True}]
    steps.clock[0] += 31
    assert steps.take()["trips"] == [] and steps.trips == {}


def test_doors_say_what_was_answered_and_count_repeats_once(live, steps):
    see = lambda *a, **k: tcp(live, steps, *a, **k)
    home = "192.168.1.9"
    for port, answer in ((10443, "SYN ACK"), (23, "RST ACK"), (8081, None), (8081, None)):
        see(1, "8.8.8.8", home, "c", "FROM_NETWORK", "SYN", (5000, port))
        if answer:
            see(1.1, home, "8.8.8.8", "c", "TO_NETWORK", answer, (port, 5000))
    see(1, "10.1.0.5", "8.8.8.8", "a", "TO_NETWORK", "SYN")          # our own call out is no knock
    see(1, "8.8.8.8", "10.1.0.5", "a", "FROM_NETWORK", "SYN ACK", (443, 5000))
    first = steps.take()["doors"]
    steps.clock[0] += 4
    got = first + steps.take()["doors"]
    assert [(x["p"], x["r"]) for x in got] == [("web", "ok"), ("other", "no"), ("other", "none")]
    assert got[1] == {"t": "2026-12-25T00:00:01.000Z", "to": "cn-hunan-server-1", "p": "other", "r": "no", "ext": "8.8.8.0/24", "cc": "US"}


def test_gateway_publishes_machine_result_and_time_but_no_header(live, steps):
    def l7(kind, src, dst, headers, **rest):
        steps.add({"time": T, "verdict": "FORWARDED", "IP": {"source": src, "destination": dst}, "node_name": "c",
                   "l7": {"type": kind, "http": {"headers": [{"key": k, "value": v} for k, v in headers.items()], **rest.pop("http", {})}, **rest}})
    secret = {"Authorization": "Bearer hunter2", "Cookie": "hunter2", ":authority": "hunter2.example"}
    for rid, xff in (("r1", "8.8.8.8, 10.0.0.1"), ("r2", "10.250.0.3"), ("r3", "hunter2")):
        l7("REQUEST", "127.0.0.1", "10.1.0.5", {"X-Request-Id": rid, "X-Forwarded-For": xff, **secret}, http={"url": "https://hunter2.example/"})
        l7("RESPONSE", "10.1.0.5", "127.0.0.1", {"x-request-id": rid, "Set-Cookie": "hunter2"}, http={"code": 404}, latency_ns="2500000")
    l7("RESPONSE", "10.1.0.5", "127.0.0.1", {"x-request-id": "unknown"}, http={"code": 200})
    window = live.Window(steps)
    batch = window.take()
    one = {"t": "2026-12-25T00:00:00.123Z", "f": "cn-hunan-server-1", "to": "cn-hunan-home-1", "code": 404, "ms": 2.5}
    assert batch["served"] == {"n": [{"to": "cn-hunan-home-1", "code": 404, "n": 3}], "events": [{"ext": "8.8.8.0/24", "cc": "US", **one}, one, one]}
    assert "hunter2" not in json.dumps(batch) and "8.8.8.8" not in json.dumps(batch)
    assert batch["nodes"] == [{"id": "cn-hunan-home-1", "site": "cn-hunan", "kind": "home", "up": True},
                              {"id": "cn-shanghai-cloud-1", "site": "cn-shanghai", "kind": "cloud", "up": False},
                              {"id": "cn-hunan-server-1", "site": "cn-hunan", "kind": "server", "up": True}]


def test_window_keeps_traffic_inside_a_site_out_of_the_routes(live):
    window = live.Window()
    window.add({"t": T, "k": "tcp", "a": "h1", "b": "s1"})
    window.add({"t": T, "k": "tcp", "a": "h1", "b": "c1", "f": "x", "to": "y"})
    batch = window.take()
    assert batch["links"] == [{"f": "h1", "to": "s1", "n": 1}, {"f": "h1", "to": "c1", "n": 1}]
    assert batch["routes"] == [{"f": "x", "to": "y", "k": "tcp", "n": 1}] and batch["events"] == [{"t": T, "k": "tcp", "f": "x", "to": "y"}]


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
