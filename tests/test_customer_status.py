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
