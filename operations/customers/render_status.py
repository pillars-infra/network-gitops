#!/usr/bin/env python3
"""Render coarse public customer delivery status from GitHub Actions results.

Source of truth: customers/customers.json (who) + the customer's delivery
workflow runs on the default branch (what happened). Output is a shields.io
endpoint document per customer plus an index. Following the public evidence
privacy contract, outputs carry only a coarse state and a run link: no exact
timestamps, job names, namespaces or topology.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "customers" / "customers.json"
API = "https://api.github.com"

# state -> (badge message, shields color)
STATES = {
    "delivered": ("delivered", "brightgreen"),
    "degraded": ("delivered · degraded", "yellow"),
    "failing": ("failing", "red"),
    "stale": ("stale", "lightgrey"),
    "unknown": ("unknown", "lightgrey"),
}


def classify(run: dict | None, jobs: list[dict], now: dt.datetime,
             stale_after_hours: int, delivery_job_prefix: str) -> str:
    """Map the latest completed run and its jobs to a coarse public state.

    delivered: every job succeeded.
    degraded:  every delivery job succeeded, but a non-delivery gate failed
               (for example invalid acceptance state was excluded).
    failing:   any delivery job failed, or no delivery job ran while the run failed.
    stale:     no completed run within the freshness window.
    """
    if not run:
        return "unknown"
    finished = dt.datetime.fromisoformat(run["updated_at"].replace("Z", "+00:00"))
    if now - finished > dt.timedelta(hours=stale_after_hours):
        return "stale"
    if run.get("conclusion") == "success":
        return "delivered"
    delivery = [j for j in jobs if j.get("name", "").startswith(delivery_job_prefix)]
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
        (out / f"{customer['id']}.json").write_text(
            json.dumps(endpoint(customer["name"], state), indent=2) + "\n")
        index["customers"].append({
            "id": customer["id"], "name": customer["name"],
            "relationship": customer["relationship"], "state": state,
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
