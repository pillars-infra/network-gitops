#!/usr/bin/env python3
"""Merge opted-in customer network reports into one public document.

Reads only the newest `customer-network-<id>` artifact produced by the
main-branch customer-network workflow, re-validates it with the same allowlist
as the collector, renames customers to opaque cluster ids, and writes the
cluster-website schema (`pillars-network-public-v1`). Reports older than the
declared freshness window are left out rather than shown as current.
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
WORKFLOW = ".github/workflows/customer-network.yml"
SCHEMA = "pillars-network-public-v1"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


network_report = _load("network_report", ROOT / "customers" / "network_report.py")
render_status = _load("render_status", ROOT / "operations" / "customers" / "render_status.py")


def latest_network(customer: dict, token: str | None) -> dict | None:
    if not token:
        return None
    repo = customer["delivery"]["repository"]
    artifacts = render_status._get(
        f"/repos/{repo}/actions/artifacts?name=customer-network-{customer['id']}&per_page=1", token)["artifacts"]
    if not artifacts or artifacts[0].get("expired"):
        return None
    run_id = artifacts[0].get("workflow_run", {}).get("id")
    producer = render_status._get(f"/repos/{repo}/actions/runs/{run_id}", token) if run_id else {}
    if (producer.get("path") != WORKFLOW or producer.get("head_branch") != customer["delivery"]["branch"]
            or producer.get("event") not in {"schedule", "workflow_dispatch"}):
        raise ValueError("network artifact was not produced by the trusted reporting workflow")
    request = urllib.request.Request(artifacts[0]["archive_download_url"], headers={
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"})
    try:  # never forward the token to signed storage
        urllib.request.build_opener(render_status._NoRedirect).open(request, timeout=20)
        return None
    except urllib.error.HTTPError as redirect:
        location = redirect.headers.get("Location")
        if redirect.code not in (301, 302, 307) or not location:
            raise
    with urllib.request.urlopen(location, timeout=30) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))
    report = network_report.validate(json.loads(archive.read("network.json")))
    if report["customer"] != customer["id"]:
        raise ValueError("network report belongs to another customer")
    return report


def merge(reports: list[dict], now: dt.datetime, stale_after_hours: int = 3) -> dict:
    """Pure merge. Clusters become c1..cN in registry order; site ids are
    prefixed with the opaque cluster id; customer ids are dropped."""
    fresh = []
    for report in reports:
        observed = dt.datetime.strptime(report["observedHour"], "%Y-%m-%dT%H:00Z").replace(tzinfo=dt.timezone.utc)
        if now - observed <= dt.timedelta(hours=stale_after_hours):
            fresh.append(report)
    if not fresh:
        return {"schemaVersion": SCHEMA, "stale": True, "generatedAt": now.strftime("%Y-%m-%dT%H:00Z"),
                "clusters": [], "sites": [], "links": [], "history": {"t": []}}
    t = max((r["history"]["t"] for r in fresh), key=lambda rows: rows[-1])
    position = {hour: i for i, hour in enumerate(t)}

    def align(report, values):
        out = [None] * len(t)
        for hour, value in zip(report["history"]["t"], values):
            if hour in position:
                out[position[hour]] = value
        return out

    clusters, sites, links = [], [], []
    for n, report in enumerate(fresh, start=1):
        cid = f"c{n}"
        clusters.append({"id": cid, "label": f"Cluster {n}"})
        sites += [{**site, "id": f"{cid}-{site['id']}", "cluster": cid} for site in report["sites"]]
        links += [{"id": f"{cid}-{link['from']}~{cid}-{link['to']}", "from": f"{cid}-{link['from']}",
                   "to": f"{cid}-{link['to']}",
                   "history": {key: align(report, values) for key, values in link["history"].items()}}
                  for link in report["links"]]

    def across(key, digits):
        out = []
        for i in range(len(t)):
            values = sorted(v for link in links if (v := link["history"][key][i]) is not None)
            out.append(round(values[len(values) // 2], digits) if values else None)
        return out

    return {"schemaVersion": SCHEMA, "stale": False, "generatedAt": t[-1], "step": "1h",
            "clusters": clusters, "sites": sites, "links": links,
            "history": {"t": t, "p50Ms": across("p50Ms", 1), "p95Ms": across("p95Ms", 1),
                        "reachability": across("reachability", 4)}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "site" / "customer-network")
    args = parser.parse_args()
    registry = json.loads(REGISTRY.read_text())
    token = os.environ.get("GITHUB_TOKEN")
    reports = []
    for customer in registry["customers"]:
        if "network" not in customer:
            continue
        try:
            report = latest_network(customer, token)
            if report:
                reports.append(report)
        except Exception as error:  # Pages must degrade, never fail
            print(f"::warning::{customer['id']} network: {error}")
    document = merge(reports, dt.datetime.now(dt.timezone.utc))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "network.json").write_text(json.dumps(document, separators=(",", ":")) + "\n")
    print(f"network: {len(document['clusters'])} clusters, {len(document['sites'])} sites, "
          f"{len(document['links'])} links, stale={document['stale']}")


if __name__ == "__main__":
    main()
