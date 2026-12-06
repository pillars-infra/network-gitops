#!/usr/bin/env python3
"""Render independent native-reconcile, usage and legacy-delivery evidence.

Native state comes only from a validated lifecycle declaration produced by the
released kernel, never a recent read of an old ready record or Actions success.
Legacy failures remain separately visible. Public output excludes raw customer
records, topology, precise event times and identity mappings.
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import io
import json
import os
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "customers" / "customers.json"
API = "https://api.github.com"
_spec = importlib.util.spec_from_file_location(
    "usage_report", ROOT / "customers" / "usage_report.py")
usage_report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(usage_report)
_runtime_spec = importlib.util.spec_from_file_location("runtime_report", ROOT / "customers/runtime_report.py")
runtime_report = importlib.util.module_from_spec(_runtime_spec)
_runtime_spec.loader.exec_module(runtime_report)


# state -> (badge message, shields color)
STATES = {
    "delivered": ("delivered", "brightgreen"),
    "degraded": ("delivered · degraded", "yellow"),
    "failing": ("failing", "red"),
    "stale": ("stale", "lightgrey"),
    "unknown": ("unknown", "lightgrey"),
    "manual": ("manual delivery", "lightgrey"),
}


def classify(run: dict | None, jobs: list[dict], now: dt.datetime,
             stale_after_hours: int, delivery_job_prefix: str) -> str:
    """Map the latest completed run and its jobs to a coarse public state.

    delivered: every job succeeded.
    degraded:  every delivery job succeeded, but a non-delivery gate failed
               (for example invalid acceptance state was excluded).
    failing:   any delivery job failed, or no delivery job ran while the run failed.
    stale:     no completed run within the freshness window.
    manual:    the run delivered other releases but none of this customer's
               (its releases are excluded from scheduled replay).
    """
    if not run:
        return "unknown"
    finished = dt.datetime.fromisoformat(run["updated_at"].replace("Z", "+00:00"))
    if now - finished > dt.timedelta(hours=stale_after_hours):
        return "stale"
    delivery = [j for j in jobs if j.get("name", "").startswith(delivery_job_prefix)]
    any_delivery = [j for j in jobs if j.get("name", "").startswith("reconcile")]
    if any_delivery and not delivery:
        # The scheduled replay ran but excludes this customer's releases.
        return "manual"
    if run.get("conclusion") == "success":
        return "delivered"
    bad = {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}
    if delivery and all(j.get("conclusion") == "success" for j in delivery):
        return "degraded"
    if any(j.get("conclusion") in bad for j in delivery) or run.get("conclusion") in bad:
        return "failing"
    return "unknown"


def endpoint(name: str, state: str) -> dict:
    message, color = STATES[state]
    return {"schemaVersion": 1, "label": name, "message": message, "color": color,
            "cacheSeconds": 1800}


def usage_state(report: dict | None, now: dt.datetime, stale_after_hours: int) -> str:
    """reporting | stale | not-reporting, from a validated report."""
    if not report:
        return "not-reporting"
    observed = dt.datetime.strptime(report["observedHour"], "%Y-%m-%dT%H:00Z").replace(
        tzinfo=dt.timezone.utc)
    if now - observed > dt.timedelta(hours=stale_after_hours + 1):
        return "stale"
    return "reporting"


def usage_endpoint(name: str, report: dict | None, state: str) -> dict:
    message, color = {
        "reporting": (usage_report.badge_message(report) if report else "", "blue"),
        "stale": ("stale", "lightgrey"),
        "not-reporting": ("not reporting", "lightgrey"),
    }[state]
    return {"schemaVersion": 1, "label": f"{name} usage", "message": message,
            "color": color, "cacheSeconds": 1800}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def latest_report(customer: dict, token: str | None, member: str = "report.json") -> tuple[dict, str] | None:
    """Download and re-validate the newest customer-usage-<id> artifact."""
    if not token:
        return None
    repo = customer["delivery"]["repository"]
    artifacts = _get(f"/repos/{repo}/actions/artifacts?name=customer-usage-{customer['id']}"
                     "&per_page=1", token)["artifacts"]
    if not artifacts or artifacts[0].get("expired"):
        return None
    run_id = artifacts[0].get("workflow_run", {}).get("id")
    if not run_id:
        raise ValueError("report artifact has no workflow provenance")
    producer = _get(f"/repos/{repo}/actions/runs/{run_id}", token)
    if (producer.get("path") != ".github/workflows/customer-usage.yml"
            or producer.get("head_branch") != customer["delivery"]["branch"]
            or producer.get("event") not in {"schedule", "workflow_dispatch", "workflow_run"}):
        raise ValueError("report artifact was not produced by the trusted reporting workflow")
    request = urllib.request.Request(artifacts[0]["archive_download_url"], headers={
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"})
    try:  # GitHub answers 302 to signed storage; never forward the token there
        urllib.request.build_opener(_NoRedirect).open(request, timeout=20)
        return None
    except urllib.error.HTTPError as redirect:
        location = redirect.headers.get("Location")
        if redirect.code not in (301, 302, 307) or not location:
            raise
    with urllib.request.urlopen(location, timeout=30) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))
    if member not in archive.namelist():
        return None
    value = json.loads(archive.read(member))
    report = (runtime_report.validate(value) if member == "runtime.json" else usage_report.validate(value))
    if report["customer"] != customer["id"]:
        raise ValueError("usage report belongs to another customer")
    return report, producer["html_url"]


def latest_usage(customer: dict, token: str | None) -> dict | None:
    evidence = latest_report(customer, token)
    return evidence[0] if evidence else None


def latest_runtime(customer: dict, token: str | None) -> tuple[dict | None, str | None]:
    evidence = latest_report(customer, token, "runtime.json")
    return evidence if evidence else (None, None)


def runtime_state(report: dict | None, now: dt.datetime, stale_hours: int) -> str:
    if not report:
        return "not-reporting"
    observed = dt.datetime.strptime(report["observedHour"], "%Y-%m-%dT%H:00Z").replace(tzinfo=dt.timezone.utc)
    if now - observed > dt.timedelta(hours=stale_hours + 1):
        return "stale"
    return "applied"


def runtime_endpoint(name: str, state: str) -> dict:
    message, color = {"off": ("reporting off", "lightgrey"),
                      "not-reporting": ("not reporting", "lightgrey"),
                      "stale": ("stale", "lightgrey"),
                      "applied": ("native reconcile applied", "brightgreen")}[state]
    return {"schemaVersion": 1, "label": name, "message": message, "color": color, "cacheSeconds": 1800}


def _get(path: str, token: str | None) -> dict:
    request = urllib.request.Request(API + path, headers={
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        **({"Authorization": f"Bearer {token}"} if token else {}),
    })
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def latest(customer: dict, token: str | None) -> tuple[dict | None, list[dict]]:
    d = customer["delivery"]
    runs = _get(f"/repos/{d['repository']}/actions/workflows/{d['workflow']}/runs"
                f"?branch={d['branch']}&status=completed&per_page=1", token)["workflow_runs"]
    if not runs:
        return None, []
    jobs = _get(f"/repos/{d['repository']}/actions/runs/{runs[0]['id']}/jobs?per_page=100",
                token)["jobs"]
    return runs[0], jobs


def render(registry: dict, out: Path, token: str | None, now: dt.datetime) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    index = {"schemaVersion": 1, "customers": []}
    for customer in registry["customers"]:
        d = customer["delivery"]
        try:
            run, jobs = latest(customer, token)
            state = classify(run, jobs, now, d["staleAfterHours"], d["deliveryJobPrefix"])
        except Exception as error:  # status must degrade to unknown, never fail Pages
            print(f"::warning::{customer['id']}: {error}")
            run, state = None, "unknown"
        (out / f"{customer['id']}-delivery.json").write_text(
            json.dumps(endpoint(customer["name"] + " legacy delivery", state), indent=2) + "\n")
        runtime, native_evidence_url = None, None
        try:
            if "usage" in customer:
                runtime, native_evidence_url = latest_runtime(customer, token)
        except Exception as error:
            print(f"::warning::{customer['id']} runtime: {error}")
        native_state = runtime_state(runtime, now, customer["usage"]["staleAfterHours"]) if "usage" in customer else "off"
        (out / f"{customer['id']}.json").write_text(
            json.dumps(runtime_endpoint(customer["name"], native_state), indent=2) + "\n")
        (out / f"{customer['id']}-native.json").write_text(
            json.dumps(runtime_endpoint(customer["name"], native_state), indent=2) + "\n")
        report, usage = None, None
        if "usage" in customer:
            try:
                report = latest_usage(customer, token)
            except Exception as error:
                print(f"::warning::{customer['id']} usage: {error}")
            usage = usage_state(report, now, customer["usage"]["staleAfterHours"])
            (out / f"{customer['id']}-usage.json").write_text(
                json.dumps(usage_endpoint(customer["name"], report, usage), indent=2) + "\n")
        index["customers"].append({
            "id": customer["id"], "name": customer["name"],
            "relationship": customer["relationship"], "state": native_state,
            "runtime": {"state": native_state, "report": runtime,
                        "evidenceURL": native_evidence_url or f"https://github.com/{d['repository']}/actions/workflows/customer-usage.yml"},
            "legacyDelivery": {"state": state, "evidenceURL": run["html_url"] if run else None},
            "usage": {"state": usage, "report": report} if usage else None,
            "evidenceURL": run["html_url"] if run else
            f"https://github.com/{d['repository']}/actions/workflows/{d['workflow']}",
        })
    (out / "index.json").write_text(json.dumps(index, indent=2) + "\n")
    return index


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "site" / "customer-status")
    args = parser.parse_args()
    registry = json.loads(REGISTRY.read_text())
    index = render(registry, args.out, os.environ.get("GITHUB_TOKEN"),
                   dt.datetime.now(dt.timezone.utc))
    print(json.dumps(index, indent=2))


if __name__ == "__main__":
    main()
