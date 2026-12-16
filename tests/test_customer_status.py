import datetime as dt
import importlib.util
import json
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "render_status", ROOT / "operations/customers/render_status.py")
render_status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(render_status)

NOW = dt.datetime(2026, 12, 6, 18, 0, tzinfo=dt.timezone.utc)


def run(conclusion, hours_ago=1):
    finished = (NOW - dt.timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")
    return {"conclusion": conclusion, "updated_at": finished, "html_url": "https://x"}


def job(name, conclusion):
    return {"name": name, "conclusion": conclusion}


def classify(r, jobs):
    return render_status.classify(r, jobs, NOW, 36, "reconcile")


def test_registry_matches_schema_and_workflows_exist():
    registry = json.loads((ROOT / "customers/customers.json").read_text())
    jsonschema.validate(registry, json.loads((ROOT / "customers/schema.json").read_text()))
    for customer in registry["customers"]:
        assert (ROOT / customer["intentRoot"]).is_dir()
        assert (ROOT / ".github/workflows" / customer["delivery"]["workflow"]).is_file()


def test_success_is_delivered():
    assert classify(run("success"), [job("reconcile (a)", "success")]) == "delivered"


def test_gate_failure_with_green_delivery_is_degraded():
    jobs = [job("select", "success"), job("reconcile (a)", "success"),
            job("selection-status", "failure")]
    assert classify(run("failure"), jobs) == "degraded"


def test_delivery_failure_is_failing():
    jobs = [job("reconcile (a)", "success"), job("reconcile (b)", "failure")]
    assert classify(run("failure"), jobs) == "failing"


def test_select_failure_without_delivery_is_failing():
    assert classify(run("failure"), [job("select", "failure")]) == "failing"


def test_old_run_is_stale_and_missing_run_unknown():
    assert classify(run("success", hours_ago=48), []) == "stale"
    assert classify(None, []) == "unknown"


def test_endpoint_is_coarse():
    body = render_status.endpoint("RE8CH", "degraded")
    assert set(body) == {"schemaVersion", "label", "message", "color", "cacheSeconds"}
    assert body["color"] == "yellow"


def test_customer_without_jobs_in_replay_is_manual():
    jobs = [job("reconcile (networking-native-ops)", "success"), job("selection-status", "failure")]
    assert render_status.classify(run("failure"), jobs, NOW, 36,
                                  "reconcile (networking-native-atlantic-") == "manual"


# --- declared usage report -------------------------------------------------

usage_report = render_status.usage_report


def node(arch="amd64", provider="hcloud://12345678"):
    return {"metadata": {"name": "secret-host", "labels": {"x": "y"}},
            "spec": {"providerID": provider},
            "status": {"nodeInfo": {"architecture": arch, "kubeletVersion": "v1.33.4+k3s1"},
                       "addresses": [{"address": "10.0.0.1"}]}}


def report(nodes=5):
    return usage_report.summarize({"gitVersion": "v1.33.4+k3s1"}, [node() for _ in range(nodes)],
                                  "0.1.0-candidate.1", "re8ch", NOW)


def test_summary_is_coarse_and_drops_identifiers():
    body = usage_report.validate(report())
    assert body["kubernetes"] == {"minor": "1.33", "distribution": "k3s"}
    assert body["platform"] == {"provider": "hcloud", "architectures": ["amd64"]}
    assert body["scale"] == {"nodes": "4-10"}
    assert body["observedHour"] == "2026-12-06T18:00Z"
    text = json.dumps(body)
    for leaked in ("secret-host", "10.0.0.1", "12345678", "1.33.4"):
        assert leaked not in text


def test_node_buckets():
    assert [usage_report.node_bucket(n) for n in (1, 3, 4, 50, 51, 999)] == \
        ["1", "2-3", "4-10", "11-50", "51-200", "201+"]


def test_validate_rejects_extra_fields_and_free_text():
    import pytest
    extra = report(); extra["hostnames"] = ["a"]
    with pytest.raises(ValueError):
        usage_report.validate(extra)
    smuggled = report(); smuggled["kubernetes"]["distribution"] = "10.0.0.1"
    with pytest.raises(ValueError):
        usage_report.validate(smuggled)
    unknown = usage_report.summarize({"gitVersion": "v1.33.4"}, [node("mips", "corp-internal://x")],
                                     "1", "re8ch", NOW)
    assert unknown["platform"] == {"provider": "other", "architectures": ["other"]}
    usage_report.validate(unknown)


def test_usage_state_and_badge():
    body = report()
    assert render_status.usage_state(body, NOW, 24) == "reporting"
    assert render_status.usage_state(body, NOW + dt.timedelta(hours=30), 24) == "stale"
    assert render_status.usage_state(None, NOW, 24) == "not-reporting"
    badge = render_status.usage_endpoint("RE8CH", body, "reporting")
    assert badge["message"] == "v0.1.0-candidate.1 · k8s 1.33 k3s · 4-10 nodes"


def test_access_grant_is_read_only_and_minimal():
    import yaml
    docs = list(yaml.safe_load_all((ROOT / "customers/access/base/reader.yaml").read_text()))
    assert [d["kind"] for d in docs] == ["ClusterRole", "ClusterRoleBinding"]
    assert docs[0]["rules"] == [
        {"apiGroups": [""], "resources": ["nodes"], "verbs": ["list"]},
        {"nonResourceURLs": ["/version"], "verbs": ["get"]}]
    registry = json.loads((ROOT / "customers/customers.json").read_text())
    for customer in (c for c in registry["customers"] if "usage" in c):
        overlay = (ROOT / f"customers/access/overlays/{customer['id']}/kustomization.yaml").read_text()
        assert ("pillars-customer-report:re8ch" if customer["id"] == "re8ch" else customer["usage"]["environment"]) in overlay


def test_collect_reads_only_version_and_nodes(monkeypatch):
    calls = []

    class Result:
        returncode = 0

        def __init__(self, stdout):
            self.stdout = stdout

    def fake_run(argv, **_):
        calls.append(argv[2:])
        if "--raw=/version" in argv:
            return Result(json.dumps({"gitVersion": "v1.33.4+k3s1"}))
        return Result(json.dumps({"items": [node(), node("arm64")]}))

    monkeypatch.setattr(usage_report.subprocess, "run", fake_run)
    body = usage_report.collect("atlantic", "main+5964a8c")
    assert calls == [["get", "--raw=/version"], ["get", "nodes", "--chunk-size=500", "-o", "json"]]
    assert body["scale"] == {"nodes": "2-3"} and body["platform"]["architectures"] == ["amd64", "arm64"]
    assert usage_report.badge_message(body) == "main+5964a8c · k8s 1.33 k3s · 2-3 nodes"

# Real native lifecycle proof is separate from an unrelated delivery workflow.
runtime_report = render_status.runtime_report


def native_record():
    return {'metadata': {'uid': 'private-record-uid', 'annotations': {
        'infra.pillars.io/installation': 'private-target-uid',
        'infra.pillars.io/managed-by': 'pillars-installer'}},
        'data': {'installation.json': json.dumps({
            'schemaVersion': 1, 'mode': 'customer', 'state': 'ready',
            'fieldManager': 'pillars-installer', 'targetUID': 'private-target-uid',
            'uidMap': {'secret-object-name': 'private-object-uid'},
            'runtimeReceipt': {'apiVersion': runtime_report.API_VERSION,
                'pillarsVersion': '0.1.0-candidate.6+1234567', 'outcome': 'applied',
                'verification': 'not_inferred', 'observedHour': '2026-12-06T18:00Z'}})}}


def test_runtime_declaration_does_not_publish_raw_record_or_infer_health():
    body = runtime_report.summarize(native_record(), 'atlantic', 'private-record-uid')
    assert body['customer'] == 'atlantic' and body['verification'] == 'not_inferred'
    assert render_status.runtime_state(body, NOW, 24) == 'applied'
    assert render_status.runtime_state(body, NOW + dt.timedelta(hours=26), 24) == 'stale'
    assert render_status.runtime_state(None, NOW, 24) == 'not-reporting'
    assert 'private' not in json.dumps(body) and 'secret-object-name' not in json.dumps(body)


def test_ready_record_without_native_receipt_and_wrong_customer_binding_rejected():
    import pytest
    record = native_record()
    with pytest.raises(ValueError, match='identity mismatch'):
        runtime_report.summarize(record, 're8ch', 'another-record')
    data = json.loads(record['data']['installation.json']); del data['runtimeReceipt']
    record['data']['installation.json'] = json.dumps(data)
    with pytest.raises(ValueError, match='no native lifecycle receipt'):
        runtime_report.summarize(record, 'atlantic', 'private-record-uid')


def test_report_rejects_additional_receipt_payload():
    import pytest
    record = native_record(); data = json.loads(record['data']['installation.json'])
    data['runtimeReceipt']['resourceCount'] = 22
    record['data']['installation.json'] = json.dumps(data)
    with pytest.raises(ValueError, match='allowlist'):
        runtime_report.summarize(record, 'atlantic', 'private-record-uid')


def test_render_keeps_native_success_independent_of_legacy_failure(monkeypatch, tmp_path):
    customer = json.loads((ROOT / 'customers/customers.json').read_text())['customers'][0]
    native = runtime_report.summarize(native_record(), 're8ch', 'private-record-uid')
    monkeypatch.setattr(render_status, 'latest', lambda *_: (run('failure'), [job('reconcile (legacy)', 'failure')]))
    monkeypatch.setattr(render_status, 'latest_runtime', lambda *_: (native, 'https://github.com/pillars-infra/network-gitops/actions/runs/123456'))
    monkeypatch.setattr(render_status, 'latest_usage', lambda *_: report())
    value = render_status.render({'customers': [customer]}, tmp_path, 'unused', NOW)
    row = value['customers'][0]
    assert row['state'] == 'applied' and row['legacyDelivery']['state'] == 'failing'
    assert row['runtime']['evidenceURL'].endswith('/runs/123456')
    assert json.loads((tmp_path / 're8ch.json').read_text())['color'] == 'brightgreen'
    assert json.loads((tmp_path / 're8ch-native.json').read_text()) == json.loads((tmp_path / 're8ch.json').read_text())
    assert json.loads((tmp_path / 're8ch-delivery.json').read_text())['color'] == 'red'
    assert 'private' not in json.dumps(value)
    # Observation time belongs to the native producer, never refreshed by render.
    stale = render_status.render({'customers': [customer]}, tmp_path, 'unused', NOW + dt.timedelta(hours=26))
    assert stale['customers'][0]['state'] == 'stale'
    assert stale['customers'][0]['runtime']['report']['observedHour'] == native['observedHour']


def test_disabled_reporting_never_observes_customer_or_claims_applied(monkeypatch, tmp_path):
    customer = json.loads((ROOT / 'customers/customers.json').read_text())['customers'][0]
    del customer['usage']
    monkeypatch.setattr(render_status, 'latest', lambda *_: (run('success'), [job('reconcile (legacy)', 'success')]))
    def forbidden(*_):
        raise AssertionError('disabled customer must not be collected')
    monkeypatch.setattr(render_status, 'latest_runtime', forbidden)
    monkeypatch.setattr(render_status, 'latest_usage', forbidden)
    value = render_status.render({'customers': [customer]}, tmp_path, 'unused', NOW)
    assert value['customers'][0]['state'] == 'off'
    assert value['customers'][0]['runtime']['report'] is None
    assert value['customers'][0]['legacyDelivery']['state'] == 'delivered'


def test_readme_only_shows_current_customer_badges():
    for filename in ('README.md', 'README.zh.md'):
        text = (ROOT / filename).read_text()
        assert 'Migration history' not in text and '迁移历史' not in text
        assert '-delivery.json' not in text and '/badge.svg' not in text
        assert text.count('img.shields.io/') == 4
        for customer in ('re8ch', 'atlantic'):
            for metric in ('native', 'usage'):
                assert f'customer-status%2F{customer}-{metric}.json' in text
