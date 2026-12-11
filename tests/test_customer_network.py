import datetime as dt
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


network_report = load("network_report", "customers/network_report.py")
render_network = load("render_network", "operations/customers/render_network.py")
NOW = dt.datetime(2026, 12, 10, 9, 41, tzinfo=dt.timezone.utc)
SITES = [{"id": "hunan", "city": "Hunan", "lat": 28, "lng": 113, "role": "control", "regions": ["cn-hunan"]},
         {"id": "sh", "city": "Shanghai", "lat": 31, "lng": 121, "role": "gateway", "regions": ["cn-shanghai"]},
         {"id": "eu", "city": "Helsinki", "lat": 60, "lng": 25, "role": "worker", "regions": ["fi-hel1"]}]
REGIONS = {"node-a": "cn-hunan", "node-b": "cn-hunan", "node-c": "cn-shanghai", "node-x": "cn-unverified"}


def path(src, dst, plane, successes, p50, p95):
    return {"sourceNode": src, "targetNode": dst, "targetPlane": plane, "address": "10.0.0.9", "port": 4241,
            "attempts": 20, "successes": successes, "p50Ms": p50, "p95Ms": p95}


def probes():
    return [
        {"sourceNode": "node-a", "paths": [
            path("node-a", "node-c", "host", 0, None, None),       # host plane down
            path("node-a", "node-c", "pod", 20, 34.0, 37.0),       # pod plane reaches
            path("node-a", "node-b", "host", 20, 8.0, 9.0),        # intra-site: dropped
            path("node-a", "node-x", "host", 20, 1.0, 1.0)]},      # undeclared region: dropped
        {"sourceNode": "node-b", "paths": [path("node-b", "node-c", "host", 19, 30.0, 33.0)]},
    ]


def report(now=NOW):
    return network_report.summarize("re8ch", SITES, REGIONS, probes(), now)


def test_reduces_to_site_pairs_without_node_identity():
    body = report()
    text = json.dumps(body)
    for private in ("node-a", "node-b", "node-c", "node-x", "10.0.0.9", "4241", "cn-hunan"):
        assert private not in text
    assert [s["id"] for s in body["sites"]] == ["hunan", "sh"]
    assert body["sites"][0]["nodes"] == "1-3"
    [link] = body["links"]
    assert (link["from"], link["to"]) == ("hunan", "sh")
    assert link["history"]["p50Ms"] == [32.0]          # median of best planes 34 and 30
    assert link["history"]["reachability"] == [0.975]  # median of 1.0 and 0.95
    assert body["history"]["t"] == ["2026-12-10T09:00Z"]


def test_validate_rejects_fields_outside_allowlist():
    body = report()
    body["sites"][0]["ip"] = "1.2.3.4"
    with pytest.raises(ValueError):
        network_report.validate(body)
    body = report()
    body["sites"][0]["lat"] = 31.23
    with pytest.raises(ValueError):
        network_report.validate(body)


def test_collect_reads_only_nodes_and_named_probe_configmaps(monkeypatch):
    calls = []

    class Result:
        def __init__(self, stdout, code=0):
            self.stdout, self.returncode = stdout, code

    def fake_run(argv, **_):
        calls.append(argv[2:])
        if argv[3] == "nodes":
            return Result(json.dumps({"items": [{"metadata": {"name": n, "labels": {network_report.REGION_LABEL: r}}}
                                                for n, r in REGIONS.items()]}))
        name = argv[4]
        result = next((p for p in probes() if f"-{p['sourceNode']}-host" in name), None)
        if not result:
            return Result("", 1)
        return Result(json.dumps({"data": {"result.json": json.dumps({**result, "observedAt": "2026-12-10T09:35:00Z"})}}))

    monkeypatch.setattr(network_report.subprocess, "run", fake_run)
    monkeypatch.setattr(network_report, "load_declaration", lambda _: SITES)
    body = network_report.collect("re8ch", NOW)
    assert body["links"][0]["history"]["p50Ms"] == [32.0]
    assert calls[0][:2] == ["get", "nodes"]
    for argv in calls[1:]:
        assert argv[:2] == ["get", "configmap"] and argv[2].startswith("advanced-fabric-probe-")
        assert argv[3:5] == ["-n", "kube-system"]


def test_merge_accumulates_history_and_renames_customers():
    first = render_network.merge([report(NOW - dt.timedelta(hours=1))], NOW - dt.timedelta(hours=1))
    second = render_network.merge([report()], NOW, previous=json.loads(json.dumps(first)))
    assert second["schemaVersion"] == "pillars-network-public-v1" and not second["stale"]
    assert second["history"]["t"] == ["2026-12-10T08:00Z", "2026-12-10T09:00Z"]
    assert second["clusters"] == [{"id": "c1", "label": "Cluster 1"}]
    assert "re8ch" not in json.dumps(second)
    [link] = second["links"]
    assert link["id"] == "c1-hunan~c1-sh" and link["history"]["p50Ms"] == [32.0, 32.0]
    # no fresh report: history kept, document marked stale
    later = render_network.merge([], NOW + dt.timedelta(hours=5), previous=second)
    assert later["stale"] and later["history"]["t"] == second["history"]["t"]


def test_declared_sites_and_network_grant_are_narrow():
    registry = json.loads((ROOT / "customers/customers.json").read_text())
    for customer in (c for c in registry["customers"] if "network" in c):
        assert "usage" in customer  # network rides on the usage identity
        for site in customer["network"]["sites"]:
            assert isinstance(site["lat"], int) and isinstance(site["lng"], int) and site["regions"]
        overlay = yaml.safe_load((ROOT / f"customers/access/overlays/{customer['id']}/kustomization.yaml").read_text())
        assert "../../network" in overlay.get("components", [])
        names = next(p for p in overlay["patches"] if p["target"]["kind"] == "Role")["patch"]
        assert all(n.startswith("advanced-fabric-probe-") for n in yaml.safe_load(names)[0]["value"])
    docs = list(yaml.safe_load_all((ROOT / "customers/access/network/network-reader.yaml").read_text()))
    assert [d["kind"] for d in docs] == ["Role", "RoleBinding"]
    assert docs[0]["metadata"]["namespace"] == "kube-system"
    assert docs[0]["rules"] == [{"apiGroups": [""], "resources": ["configmaps"],
                                 "resourceNames": ["OVERLAY-SETS-PROBE-CONFIGMAPS"], "verbs": ["get"]}]


def test_flows_summary_allowlist_and_merge():
    import datetime as dt
    flows_report = load("flows_report", "customers/flows_report.py")
    render = load("render_network", "operations/customers/render_network.py")
    customer = {"id": "x", "flows": {"sites": [
        {"id": "a", "city": "A", "lat": 1, "lng": 2, "role": "worker", "regions": ["r-a"]},
        {"id": "b", "city": "B", "lat": 3, "lng": 4, "role": "worker", "regions": ["r-b"]}]}}
    raw = {"generatedAt": "2026-12-11T10:00:00Z", "events": [
        {"t": "2026-12-11T10:00:00.123Z", "k": "https", "to": "r-a", "ext": "8.8.8.0/24", "cc": "US", "pod": "leak"},
        {"t": "2026-12-11T10:00:01Z", "k": "control", "to": "r-a", "f": "r-b"},
        {"t": "2026-12-11T10:00:02Z", "k": "control", "to": "r-a", "f": "r-a"},
        {"t": "2026-12-11T10:00:03Z", "k": "https", "to": "r-a", "ext": "10.0.0.0/24"},
        {"t": "2026-12-11T10:00:04Z", "k": "https", "to": "r-a", "ext": "8.8.8.8/32"},
        {"t": "2026-12-11T10:00:05Z", "k": "evil", "to": "r-a", "f": "r-b"},
        {"t": "2026-12-11T10:00:06Z", "k": "dns", "to": "r-zz", "f": "r-b"}]}
    out = flows_report.summarize(customer, raw)
    assert out["events"] == [
        {"t": "2026-12-11T10:00:00.123Z", "k": "https", "to": "a", "ext": "8.8.8.0/24", "cc": "US"},
        {"t": "2026-12-11T10:00:01Z", "k": "control", "to": "a", "f": "b"}]
    doc = render.merge_flows([customer], {"x": out}, None, dt.datetime(2026, 12, 11, 11, tzinfo=dt.timezone.utc))
    assert doc["clusters"] == [{"id": "c1", "label": "Cluster 1", "live": True}]
    assert {e["to"] for e in doc["events"]} == {"c1-a"} and "x" not in json.dumps(doc["clusters"])
