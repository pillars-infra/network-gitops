#!/usr/bin/env python3
"""Merge opted-in customer network reports into one public document.

Reads only the newest `customer-network-<id>` artifact produced by the
main-branch customer-usage workflow (network job), re-validates it with the same allowlist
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
WORKFLOW = ".github/workflows/customer-usage.yml"
SCHEMA = "pillars-network-public-v1"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


network_report = _load("network_report", ROOT / "customers" / "network_report.py")
advfab_snapshot = _load("advfab_snapshot", ROOT / "customers" / "advfab_snapshot.py")
render_status = _load("render_status", ROOT / "operations" / "customers" / "render_status.py")


def _artifact(customer: dict, name: str, member: str, token: str | None) -> dict | None:
    if not token:
        return None
    repo = customer["delivery"]["repository"]
    artifacts = render_status._get(
        f"/repos/{repo}/actions/artifacts?name={name}-{customer['id']}&per_page=1", token)["artifacts"]
    if not artifacts or artifacts[0].get("expired"):
        return None
    run_id = artifacts[0].get("workflow_run", {}).get("id")
    producer = render_status._get(f"/repos/{repo}/actions/runs/{run_id}", token) if run_id else {}
    if (producer.get("path") != WORKFLOW or producer.get("head_branch") != customer["delivery"]["branch"]
            or producer.get("event") not in {"schedule", "workflow_dispatch", "workflow_run"}):
        raise ValueError(f"{name} artifact was not produced by the trusted reporting workflow")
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
    return json.loads(archive.read(member))


def latest_network(customer: dict, token: str | None) -> dict | None:
    raw = _artifact(customer, "customer-network", "network.json", token)
    if raw is None:
        return None
    report = network_report.validate(raw)
    if report["customer"] != customer["id"]:
        raise ValueError("network report belongs to another customer")
    return report


def latest_advfab(customers: list[dict], token: str | None, now: dt.datetime) -> dict | None:
    """Newest fresh AdvFab field snapshot from an opted-in customer, re-validated."""
    for customer in (c for c in customers if "advfabSnapshot" in c):
        try:  # Pages must degrade, never fail
            raw = _artifact(customer, "customer-advfab", "advfab-snapshot.json", token)
            if raw is None:
                continue
            doc = advfab_snapshot.validate(raw)
        except Exception as error:
            print(f"::warning::{customer['id']} advfab snapshot: {error}")
            continue
        generated = dt.datetime.fromisoformat(doc["generatedAt"].replace("Z", "+00:00"))
        if now - generated <= dt.timedelta(hours=customer["advfabSnapshot"]["staleAfterHours"]):
            return doc
    return None


def _hour(value: str) -> dt.datetime:
    return dt.datetime.strptime(value, "%Y-%m-%dT%H:00Z").replace(tzinfo=dt.timezone.utc)


def merge(reports: list[dict], now: dt.datetime, previous: dict | None = None,
          stale_after_hours: int = 3) -> dict:
    """Pure merge into the public document, accumulating a rolling history.

    Each report carries the current hour. Hours already published in
    `previous` are kept (newest wins for the same hour), trimmed to 168.
    Clusters become c1..cN in registry order; customer ids are dropped.
    """
    fresh = [r for r in reports if now - _hour(r["observedHour"]) <= dt.timedelta(hours=stale_after_hours)]
    previous = previous if previous and previous.get("schemaVersion") == SCHEMA else None
    series: dict[str, dict[str, dict[str, float | None]]] = {}
    endpoints: dict[str, tuple[str, str]] = {}
    sites: dict[str, dict] = {}
    hours: set[str] = set()
    if previous:
        for site in previous.get("sites", []):
            sites[site["id"]] = {k: site.get(k) for k in ("id", "cluster", "city", "lat", "lng", "nodes", "role")}
        prev_t = previous.get("history", {}).get("t", [])
        hours.update(prev_t)
        for link in previous.get("links", []):
            endpoints[link["id"]] = (link["from"], link["to"])
            slot = series.setdefault(link["id"], {})
            for key, values in link["history"].items():
                if key in ("p50Ms", "p95Ms", "reachability"):
                    for hour, value in zip(prev_t, values or []):
                        slot.setdefault(hour, {})[key] = value
    for n, report in enumerate(fresh, start=1):
        cid = f"c{n}"
        hour = report["observedHour"]
        hours.add(hour)
        for site in report["sites"]:
            sites[f"{cid}-{site['id']}"] = {**site, "id": f"{cid}-{site['id']}", "cluster": cid}
        for link in report["links"]:
            lid = f"{cid}-{link['from']}~{cid}-{link['to']}"
            endpoints[lid] = (f"{cid}-{link['from']}", f"{cid}-{link['to']}")
            series.setdefault(lid, {})[hour] = {key: values[0] for key, values in link["history"].items()}
    t = sorted(h for h in hours if now - _hour(h) < dt.timedelta(hours=168))[-168:]
    if not t:
        return {"schemaVersion": SCHEMA, "stale": True, "generatedAt": now.strftime("%Y-%m-%dT%H:00Z"),
                "clusters": [], "sites": [], "links": [], "history": {"t": []}}
    links = []
    for lid, by_hour in sorted(series.items()):
        history = {key: [by_hour.get(h, {}).get(key) for h in t] for key in ("p50Ms", "p95Ms", "reachability")}
        if all(v is None for v in history["p50Ms"]):
            continue
        a, b = endpoints[lid]
        if a in sites and b in sites:
            links.append({"id": lid, "from": a, "to": b, "history": history})
    used = {x for link in links for x in (link["from"], link["to"])}
    kept_sites = [site for sid, site in sorted(sites.items()) if sid in used]
    clusters = sorted({site["cluster"] for site in kept_sites}, key=lambda c: int(c[1:]))

    def across(key, digits):
        out = []
        for i in range(len(t)):
            values = sorted(v for link in links if (v := link["history"][key][i]) is not None)
            out.append(round(values[len(values) // 2], digits) if values else None)
        return out

    return {"schemaVersion": SCHEMA, "stale": now - _hour(t[-1]) > dt.timedelta(hours=stale_after_hours),
            "generatedAt": t[-1], "step": "1h",
            "clusters": [{"id": c, "label": f"Cluster {c[1:]}"} for c in clusters],
            "sites": kept_sites, "links": links,
            "history": {"t": t, "p50Ms": across("p50Ms", 1), "p95Ms": across("p95Ms", 1),
                        "reachability": across("reachability", 4)}}


def fetch_previous(url: str) -> dict | None:
    """The last published document; Pages replaces the site on every deploy,
    so the rolling history is carried forward from the public copy."""
    try:
        with urllib.request.urlopen(url, timeout=20) as response:
            return json.loads(response.read())
    except Exception as error:  # first publication, or Pages unavailable
        print(f"::warning::previous network document unavailable: {error}")
        return None


def merge_flows(customers: list[dict], reports: dict, previous: dict | None, now: dt.datetime,
                keep_hours: int = 168, cap: int = 20000) -> dict:
    """Public flow events: clusters c1..cN in registry order, rolling window."""
    clusters, sites, events = [], [], []
    for index, customer in enumerate([c for c in customers if "flows" in c], start=1):
        cid = f"c{index}"
        clusters.append({"id": cid, "label": f"Cluster {index}", "live": customer["id"] in reports})
        for site in customer["flows"]["sites"]:
            sites.append({"id": f"{cid}-{site['id']}", "cluster": cid, "city": site["city"],
                          "lat": int(site["lat"]), "lng": int(site["lng"]), "role": site["role"]})
        for e in (reports.get(customer["id"]) or {}).get("events", []):
            out = {"t": e["t"], "k": e["k"], "to": f"{cid}-{e['to']}"}
            if "f" in e:
                out["f"] = f"{cid}-{e['f']}"
            else:
                out["ext"] = e["ext"]
                if e.get("d") in ("in", "out"):
                    out["d"] = e["d"]
                if e.get("cc"):
                    out["cc"] = e["cc"]
            events.append(out)
    known = {s["id"] for s in sites}
    floor = (now - dt.timedelta(hours=keep_hours)).strftime("%Y-%m-%dT%H:%M:%S")
    seen = {(e["t"], e["to"], e.get("f"), e.get("ext")) for e in events}
    for e in (previous or {}).get("events", []):
        if e.get("to") in known and e.get("t", "") >= floor and (e["t"], e["to"], e.get("f"), e.get("ext")) not in seen:
            events.append({k: e[k] for k in ("t", "k", "to", "f", "ext", "cc", "d") if k in e})
    events.sort(key=lambda e: e["t"])
    return {"schemaVersion": "pillars-network-flows-public-v1", "generatedAt": now.strftime("%Y-%m-%dT%H:%MZ"),
            "clusters": clusters, "sites": sites, "events": events[-cap:]}


def country_lookup(month: str | None = None):
    """Best-effort IPv4 -> ISO country from the free db-ip lite CSV (CC BY 4.0). None if unreachable."""
    import bisect, csv, gzip, ipaddress
    month = month or dt.date.today().strftime("%Y-%m")
    url = f"https://download.db-ip.com/free/dbip-country-lite-{month}.csv.gz"
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (pillars-network-render)"})
        with urllib.request.urlopen(request, timeout=90) as response:
            text = gzip.decompress(response.read()).decode()
    except Exception as error:
        print(f"::warning::geo unavailable: {error}")
        return None
    starts, ends, codes = [], [], []
    for row in csv.reader(io.StringIO(text)):
        if len(row) == 3 and ":" not in row[0]:
            starts.append(int(ipaddress.IPv4Address(row[0])))
            ends.append(int(ipaddress.IPv4Address(row[1])))
            codes.append(row[2])

    def lookup(prefix: str) -> str | None:
        value = int(ipaddress.IPv4Network(prefix).network_address)
        index = bisect.bisect_right(starts, value) - 1
        code = codes[index] if index >= 0 and value <= ends[index] else None
        return code if code and len(code) == 2 and code != "ZZ" else None
    return lookup


def fill_countries(flows: dict, lookup) -> None:
    for event in flows["events"]:
        if "ext" in event and not event.get("cc") and lookup:
            code = lookup(event["ext"])
            if code:
                event["cc"] = code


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
    previous = fetch_previous(f"{registry['publicStatusBase'].rsplit('/', 1)[0]}/customer-network/network.json")
    document = merge(reports, dt.datetime.now(dt.timezone.utc), previous)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "network.json").write_text(json.dumps(document, separators=(",", ":")) + "\n")
    flow_reports = {}
    for customer in registry["customers"]:
        if "flows" not in customer:
            continue
        try:
            raw = _artifact(customer, "customer-flows", "flows.json", token)
            if raw and raw.get("customer") == customer["id"]:
                flow_reports[customer["id"]] = raw
        except Exception as error:
            print(f"::warning::{customer['id']} flows: {error}")
    flows = merge_flows(registry["customers"], flow_reports,
                        fetch_previous(f"{registry['publicStatusBase'].rsplit('/', 1)[0]}/customer-network/flows.json"),
                        dt.datetime.now(dt.timezone.utc))
    if any("ext" in e and not e.get("cc") for e in flows["events"]):
        fill_countries(flows, country_lookup())
    (args.out / "flows.json").write_text(json.dumps(flows, separators=(",", ":")) + "\n")
    advfab = latest_advfab(registry["customers"], token, dt.datetime.now(dt.timezone.utc))
    if advfab:
        (args.out / "advfab-snapshot.json").write_text(json.dumps(advfab, separators=(",", ":")) + "\n")
    print(f"advfab snapshot: {advfab['generatedAt'] if advfab else 'none fresh'}")
    print(f"flows: {len(flows['clusters'])} clusters, {len(flows['events'])} events")
    print(f"network: {len(document['clusters'])} clusters, {len(document['sites'])} sites, "
          f"{len(document['links'])} links, stale={document['stale']}")


if __name__ == "__main__":
    main()
