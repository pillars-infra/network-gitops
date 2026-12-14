import datetime as dt
import hashlib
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


projector = load("advfab_projector", "customers/access/advfab-snapshot/projector.py")
snapshot = load("advfab_snapshot", "customers/advfab_snapshot.py")
render_network = load("render_network", "operations/customers/render_network.py")
NOW = dt.datetime(2026, 12, 14, 13, 37, tzinfo=dt.timezone.utc)


def assessment(name, state, ready, observed="2026-12-14T13:35:25Z"):
    status = {"state": state, "observedAt": observed, "evidenceRefs": ["path-quality-v1", "dns-quality-v1"],
              "pathEvidence": {"currentPathMeasured": True, "reachable": True, "address": "10.0.0.9"}}
    if ready is not None:
        status["nodeReady"] = ready
    return {"metadata": {"name": name, "uid": "u-1", "resourceVersion": "9"},
            "spec": {"node": name, "peer": "192.168.1.1"}, "status": status}


def document():
    return projector.project(
        [assessment("node-r640", "Ready", True), assessment("node-zan", "Stale", False, "2026-12-14T13:35:10.512+08:00"), assessment("tls-1e52a3", "Ready", None)],
        [{"metadata": {"name": "redundancy-independence-churn"}, "status": {"state": "Open", "missingEvidence": ["a"] * 6}}],
        [{"status": {"state": "Complete"}}, {"status": {"state": "Incomplete"}}, {}],
        "re8ch-k3s", NOW)


def test_projection_keeps_only_counts_states_and_domain_separated_fingerprints():
    doc = document()
    text = json.dumps(doc)
    for private in ("node-r640", "node-zan", "tls-1e52a3", "10.0.0.9", "192.168", "u-1", "resourceVersion", "re8ch-k3s", "churn"):
        assert private not in text
    expected = hashlib.sha256(b"advfab.org/public-v1\0node-r640").hexdigest()[:12]
    assert expected in {r["id"] for r in doc["pathAssessments"]}
    assert doc["source"]["cluster"] == "0c80f5a800ef"  # matches the 2026-10-12 published fingerprint
    assert {r["nodeReady"] for r in doc["pathAssessments"]} == {True, False, None}
    assert doc["nodeReadiness"] == {"true": 1, "false": 1}
    assert doc["stateDistribution"]["observationEpisodes"] == {"Complete": 1, "Incomplete": 1, "unknown": 1}
    assert doc["pathAssessments"][0]["pathEvidence"] == 3
    assert "2026-12-14T05:35:10Z" in {r["observedAt"] for r in doc["pathAssessments"]}
    assert snapshot.validate(doc) == doc


@pytest.mark.parametrize("mutate", [
    lambda d: d["pathAssessments"][0].update(id="node-r640"),
    lambda d: d["pathAssessments"][0].update(state="10.0.0.9"),
    lambda d: d["pathAssessments"][0].update(observedAt="yesterday"),
    lambda d: d["privacy"].update(rawIdentifiersPublished=True),
    lambda d: d["totals"].update(pathAssessments=99),
    lambda d: d["source"].update(cluster="re8ch-k3s"),
])
def test_validate_rejects_anything_outside_the_allowlist(mutate):
    doc = document()
    mutate(doc)
    with pytest.raises((ValueError, KeyError)):
        snapshot.validate(doc)


def test_validate_drops_unknown_fields():
    doc = document()
    doc["pathAssessments"][0]["node"] = "node-r640"
    doc["extra"] = {"peer": "192.168.1.1"}
    assert "192.168" not in json.dumps(snapshot.validate(doc))
    assert "node-r640" not in json.dumps(snapshot.validate(doc))


def test_render_publishes_only_fresh_snapshots(monkeypatch):
    customers = [{"id": "re8ch", "advfabSnapshot": {"staleAfterHours": 6}}]
    monkeypatch.setattr(render_network, "_artifact", lambda *a: document())
    assert render_network.latest_advfab(customers, "t", NOW + dt.timedelta(hours=1))["generatedAt"] == "2026-12-14T13:37:00Z"
    assert render_network.latest_advfab(customers, "t", NOW + dt.timedelta(hours=7)) is None
    monkeypatch.setattr(render_network, "_artifact", lambda *a: {"privacy": {}})
    assert render_network.latest_advfab(customers, "t", NOW) is None  # invalid: warn, never fail Pages


def test_cluster_grant_is_read_only_and_reporter_reads_one_configmap():
    docs = {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(
        (ROOT / "customers/access/advfab-snapshot/snapshot.yaml").read_text())}
    assert docs[("ClusterRole", "advfab-public-snapshot")]["rules"] == [{
        "apiGroups": ["networking.advfab.org"],
        "resources": ["networkpathassessments", "tradeofftriangles", "networkobservationepisodes"], "verbs": ["list"]}]
    assert docs[("Role", "advfab-public-snapshot-writer")]["rules"][0]["resourceNames"] == ["advfab-public-snapshot"]
    assert docs[("Role", "advfab-public-snapshot-reader")]["rules"] == [{
        "apiGroups": [""], "resources": ["configmaps"], "resourceNames": ["advfab-public-snapshot"], "verbs": ["get"]}]
    container = docs[("CronJob", "advfab-public-snapshot")]["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    assert "@sha256:" in container["image"]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    registry = json.loads((ROOT / "customers/customers.json").read_text())
    for customer in (c for c in registry["customers"] if "advfabSnapshot" in c):
        overlay = yaml.safe_load((ROOT / f"customers/access/overlays/{customer['id']}/kustomization.yaml").read_text())
        assert "../../advfab-snapshot" in overlay["components"]
        targets = {p["target"]["name"] for p in overlay["patches"]}
        assert {"advfab-public-snapshot-reader", "advfab-public-snapshot"} <= targets


def test_workflow_skips_unprovisioned_cluster_but_keeps_boundary_checks():
    import pathlib
    wf = pathlib.Path(__file__).resolve().parents[1].joinpath('.github/workflows/customer-usage.yml').read_text()
    step = wf.split('id: advfab', 1)[1].split('- uses:', 1)[0]
    assert 'not provisioned' in step and 'opted=false' in step
    assert 'can-i patch configmap/advfab-public-snapshot -n kube-system)" = no' in step
    assert 'can-i list networkpathassessments.networking.advfab.org)" = no' in step
