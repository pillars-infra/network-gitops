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
SITES = [{"id": "cn-east", "city": "Shanghai", "lat": 31, "lng": 121, "role": "gateway"},
         {"id": "cn-south", "city": "Guangzhou", "lat": 23, "lng": 113, "role": "worker"},
         {"id": "eu", "city": "Helsinki", "lat": 60, "lng": 25, "role": "control"}]
MEMBERS = {"node-a": "cn-east", "node-b": "cn-east", "node-c": "cn-south"}


def series(node, target, values):
    end = NOW.replace(minute=0, second=0, microsecond=0)
    start = end - dt.timedelta(hours=len(values) - 1)
    return {"metric": {"node": node, "target_node": target, "instance": "10.0.0.1:9100"},
            "values": [[(start + dt.timedelta(hours=i)).timestamp(), str(v)] for i, v in enumerate(values)]}


def report():
    results = {
        "p50Ms": [series("node-a", "node-c", [20, 22]), series("node-b", "node-c", [30, 24]),
                  series("node-a", "node-b", [1, 1]), series("node-x", "node-c", [999, 999])],
        "p95Ms": [series("node-a", "node-c", [40, 41])],
        "loss": [series("node-a", "node-c", [0, 0.01])],
    }
    return network_report.summarize("re8ch", SITES, MEMBERS, results, NOW)


def test_reduces_to_city_level_site_pairs_without_node_identity():
    body = report()
    text = json.dumps(body)
    for private in ("node-a", "node-b", "node-c", "node-x", "10.0.0.1", "instance"):
        assert private not in text
    assert [s["id"] for s in body["sites"]] == ["cn-east", "cn-south"]  # unused site dropped
    assert body["sites"][0]["nodes"] == "1-3"
    [link] = body["links"]  # intra-site and unmapped paths dropped
    assert (link["from"], link["to"]) == ("cn-east", "cn-south")
    assert link["history"]["p50Ms"][-2:] == [25.0, 23.0]  # median over node pairs
    assert link["history"]["reachability"][-1] == 0.99
    assert body["observedHour"] == "2026-12-10T09:00Z" and len(body["history"]["t"]) == 168


def test_validate_rejects_fields_outside_allowlist():
    body = report()
    body["sites"][0]["ip"] = "1.2.3.4"
    with pytest.raises(ValueError):
        network_report.validate(body)
    body = report()
    body["sites"][0]["lat"] = 31.23
    with pytest.raises(ValueError):
        network_report.validate(body)


def test_collect_runs_only_the_fixed_queries_through_the_declared_proxy(monkeypatch):
    calls = []

    class Result:
        returncode = 0
        stdout = json.dumps({"status": "success", "data": {"result": []}})

    monkeypatch.setattr(network_report.subprocess, "run", lambda argv, **_: calls.append(argv) or Result())
    monkeypatch.setenv("CUSTOMER_METRICS_SERVICE", "observability-system/vmselect-re8ch-metrics:8481")
    monkeypatch.setenv("CUSTOMER_METRICS_PATH", "/select/0/prometheus")
    monkeypatch.setenv("CUSTOMER_NETWORK_SITES", json.dumps(MEMBERS))
    body = network_report.collect("re8ch", NOW)
    assert body["links"] == []
    assert len(calls) == len(network_report.QUERIES)
    for argv in calls:
        assert argv[3].startswith("--raw=/api/v1/namespaces/observability-system/services/"
                                  "vmselect-re8ch-metrics:8481/proxy/select/0/prometheus/api/v1/query_range?")
    monkeypatch.setenv("CUSTOMER_METRICS_SERVICE", "observability-system/x:1/../../secrets")
    with pytest.raises(ValueError):
        network_report.collect("re8ch", NOW)


def test_merge_renames_customers_and_drops_stale_reports():
    fresh = report()
    stale = dict(report(), customer="atlantic", observedHour="2026-12-09T09:00Z")
    doc = render_network.merge([fresh, stale], NOW)
    assert doc["schemaVersion"] == "pillars-network-public-v1" and not doc["stale"]
    assert doc["clusters"] == [{"id": "c1", "label": "Cluster 1"}]
    assert "re8ch" not in json.dumps(doc) and "atlantic" not in json.dumps(doc)
    assert doc["links"][0]["id"] == "c1-cn-east~c1-cn-south"
    assert render_network.merge([stale], NOW)["stale"] is True


def test_declared_sites_and_network_grant_are_narrow():
    registry = json.loads((ROOT / "customers/customers.json").read_text())
    for customer in (c for c in registry["customers"] if "network" in c):
        assert "usage" in customer  # network rides on the usage identity
        for site in customer["network"]["sites"]:
            assert isinstance(site["lat"], int) and isinstance(site["lng"], int)
        overlay = yaml.safe_load((ROOT / f"customers/access/overlays/{customer['id']}/kustomization.yaml").read_text())
        assert "../../network" in overlay.get("components", [])
    docs = list(yaml.safe_load_all((ROOT / "customers/access/network/network-reader.yaml").read_text()))
    assert [d["kind"] for d in docs] == ["Role", "RoleBinding"]
    assert docs[0]["rules"] == [{"apiGroups": [""], "resources": ["services/proxy"],
                                 "resourceNames": ["OVERLAY-SETS-SERVICE"], "verbs": ["get"]}]
