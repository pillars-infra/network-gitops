#!/usr/bin/env python3
"""Declared, opt-in Pillars network report for the public network view.

Runs in the reporting workflow with the customer's dedicated read-only OIDC
identity. Besides the usage grant (`list nodes`), the customer's opt-in
network grant adds only `get` on the named Advanced Fabric conformance-probe
ConfigMaps (`advanced-fabric-probe-<node>-<plane>` in kube-system). Those
already hold fresh per-path TCP probe results. This module reads them in
memory, maps nodes to declared sites by their `topology.kubernetes.io/region`
label, and reduces everything to one hourly point per city-level site pair.
The Pages renderer accumulates hours into a rolling 7-day history.

Reported (allowlist, enforced by validate()):
  sites[]   id, city, lat/lng rounded to 1 degree, node-count bucket, role
            (declared publicly in customers.json)
  links[]   from/to site ids with p50/p95 latency (ms) and reachability
  history   the same values aggregated over all links
Per node pair, the best-reaching probe plane (host or pod) counts: its
success ratio is the pair's reachability, its p50/p95 the pair's latency. A
site pair takes the median over its node pairs.
Never reported: node names, IPs, ports, namespaces, labels, per-probe samples,
customer name (the public renderer replaces ids with "Cluster N").
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import statistics
import subprocess
import sys

API_VERSION = "network.pillars-infra.github.io/v1"
HOURS = 168
BUCKETS = ((3, "1-3"), (10, "4-10"), (50, "11-50"))
ROLES = {"gateway", "control", "worker"}
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
CITY = re.compile(r"[\w .,'-]{1,40}")
HOUR = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:00Z")

REGION_LABEL = "topology.kubernetes.io/region"
PLANES = ("host", "pod")
PROBE_NAMESPACE = "kube-system"


def probe_configmap(node: str, plane: str) -> str:
    return f"advanced-fabric-probe-{node}-{plane}"


def node_bucket(count: int) -> str:
    for limit, label in BUCKETS:
        if count <= limit:
            return label
    return "51+"


def hours_until(now: dt.datetime, count: int = HOURS) -> list[str]:
    end = now.replace(minute=0, second=0, microsecond=0)
    return [(end - dt.timedelta(hours=count - 1 - i)).strftime("%Y-%m-%dT%H:00Z") for i in range(count)]


def _round(value: float | None, digits: int) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(value, digits)


def summarize(customer: str, declared_sites: list[dict], node_regions: dict[str, str],
              probe_results: list[dict], now: dt.datetime) -> dict:
    """Pure reduction from probe results to one public hourly point.

    node_regions maps node name -> topology region label. Nodes whose region
    no declared site claims are dropped, as are paths inside one site.
    """
    hour = now.replace(minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:00Z")
    region_site = {region: s["id"] for s in declared_sites for region in s["regions"]}
    membership = {node: region_site[r] for node, r in node_regions.items() if r in region_site}
    members: dict[str, int] = {}
    for site in membership.values():
        members[site] = members.get(site, 0) + 1
    # best plane per (source node, target node)
    best: dict[tuple[str, str], dict] = {}
    for result in probe_results:
        for path in result.get("paths", []):
            a, b = membership.get(path.get("sourceNode")), membership.get(path.get("targetNode"))
            if a is None or b is None or a == b:
                continue
            attempts = int(path.get("attempts") or 0)
            if attempts <= 0:
                continue
            ratio = min(1.0, max(0.0, int(path.get("successes") or 0) / attempts))
            key = (path["sourceNode"], path["targetNode"])
            current = best.get(key)
            if current is None or ratio > current["ratio"] or (
                    ratio == current["ratio"] and (path.get("p50Ms") or math.inf) < (current["p50"] or math.inf)):
                best[key] = {"pair": tuple(sorted((a, b))), "ratio": ratio,
                             "p50": path.get("p50Ms") if ratio > 0 else None,
                             "p95": path.get("p95Ms") if ratio > 0 else None}
    pairs: dict[tuple[str, str], dict[str, list[float]]] = {}
    for value in best.values():
        slot = pairs.setdefault(value["pair"], {"p50": [], "p95": [], "ratio": []})
        slot["ratio"].append(value["ratio"])
        for key in ("p50", "p95"):
            number = value[key]
            if isinstance(number, (int, float)) and not isinstance(number, bool) and math.isfinite(number) and number >= 0:
                slot[key].append(float(number))
    links = []
    for (a, b), slot in sorted(pairs.items()):
        if not slot["p50"]:
            continue
        links.append({"from": a, "to": b, "history": {
            "p50Ms": [_round(statistics.median(slot["p50"]), 1)],
            "p95Ms": [_round(statistics.median(slot["p95"]), 1) if slot["p95"] else None],
            "reachability": [_round(statistics.median(slot["ratio"]), 4)],
        }})
    used = {s for link in links for s in (link["from"], link["to"])}
    public_sites = [{
        "id": s["id"], "city": s["city"], "lat": round(float(s["lat"])), "lng": round(float(s["lng"])),
        "nodes": node_bucket(members.get(s["id"], 1)), "role": s["role"],
    } for s in declared_sites if s["id"] in used]

    def across(key, digits):
        values = [link["history"][key][0] for link in links if link["history"][key][0] is not None]
        return [_round(statistics.median(values), digits) if values else None]

    # Reachability covers every measured site pair, including pairs with no
    # successful probe this hour (those have no latency, so draw no arc).
    pair_reach = [statistics.median(slot["ratio"]) for slot in pairs.values() if slot["ratio"]]
    return validate({
        "apiVersion": API_VERSION,
        "customer": customer,
        "observedHour": hour,
        "sites": public_sites,
        "links": links,
        "history": {"t": [hour], "p50Ms": across("p50Ms", 1), "p95Ms": across("p95Ms", 1),
                    "reachability": [_round(statistics.median(pair_reach), 4) if pair_reach else None]},
    })


def validate(report: dict) -> dict:
    """Reject anything outside the allowlist (also used by the Pages renderer)."""
    def exact(obj, keys, where):
        if not isinstance(obj, dict) or set(obj) != set(keys):
            raise ValueError(f"{where}: expected exactly {sorted(keys)}")

    def series(values, low, high, where):
        if not isinstance(values, list) or len(values) != len(report["history"]["t"]):
            raise ValueError(f"{where}: series length")
        for value in values:
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                      or not low <= value <= high):
                raise ValueError(f"{where}: out of range")

    exact(report, {"apiVersion", "customer", "observedHour", "sites", "links", "history"}, "report")
    if report["apiVersion"] != API_VERSION or not SLUG.fullmatch(str(report["customer"])):
        raise ValueError("invalid header")
    if not HOUR.fullmatch(str(report["observedHour"])):
        raise ValueError("invalid observedHour")
    exact(report["history"], {"t", "p50Ms", "p95Ms", "reachability"}, "history")
    t = report["history"]["t"]
    if not isinstance(t, list) or not 0 < len(t) <= HOURS or not all(HOUR.fullmatch(str(h)) for h in t):
        raise ValueError("invalid history.t")
    series(report["history"]["p50Ms"], 0, 60000, "history.p50Ms")
    series(report["history"]["p95Ms"], 0, 60000, "history.p95Ms")
    series(report["history"]["reachability"], 0, 1, "history.reachability")
    ids = set()
    for site in report["sites"]:
        exact(site, {"id", "city", "lat", "lng", "nodes", "role"}, "site")
        if (not SLUG.fullmatch(str(site["id"])) or not CITY.fullmatch(str(site["city"]))
                or not isinstance(site["lat"], int) or not -90 <= site["lat"] <= 90
                or not isinstance(site["lng"], int) or not -180 <= site["lng"] <= 180
                or site["nodes"] not in {label for _, label in BUCKETS} | {"51+"}
                or site["role"] not in ROLES):
            raise ValueError("invalid site")
        ids.add(site["id"])
    for link in report["links"]:
        exact(link, {"from", "to", "history"}, "link")
        exact(link["history"], {"p50Ms", "p95Ms", "reachability"}, "link.history")
        if link["from"] not in ids or link["to"] not in ids or link["from"] == link["to"]:
            raise ValueError("invalid link endpoints")
        series(link["history"]["p50Ms"], 0, 60000, "link.p50Ms")
        series(link["history"]["p95Ms"], 0, 60000, "link.p95Ms")
        series(link["history"]["reachability"], 0, 1, "link.reachability")
    return report


def load_declaration(customer: str) -> list[dict]:
    with open(os.path.join(os.path.dirname(__file__), "customers.json")) as handle:
        registry = json.load(handle)
    entry = next(c for c in registry["customers"] if c["id"] == customer)
    return entry["network"]["sites"]


def collect(customer: str, now: dt.datetime | None = None) -> dict:
    """Read node region labels and the named probe ConfigMaps with the current
    KUBECONFIG. Raw objects (which carry addresses) stay in memory; only the
    reduced, validated report is returned. A missing or unreadable probe
    ConfigMap is skipped, never guessed."""
    now = now or dt.datetime.now(dt.timezone.utc)

    def kubectl(*args: str) -> dict | None:
        result = subprocess.run(["kubectl", "--request-timeout=15s", *args],
                                capture_output=True, text=True, timeout=30)
        if result.returncode:
            return None
        return json.loads(result.stdout)

    nodes = kubectl("get", "nodes", "--chunk-size=500", "-o", "json")
    if nodes is None:
        raise RuntimeError("node list failed")
    node_regions = {n["metadata"]["name"]: n["metadata"].get("labels", {}).get(REGION_LABEL, "")
                    for n in nodes.get("items", [])}
    results = []
    for node in sorted(node_regions):
        if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]{0,61}[a-z0-9])?", node):
            continue
        for plane in PLANES:
            obj = kubectl("get", "configmap", probe_configmap(node, plane), "-n", PROBE_NAMESPACE, "-o", "json")
            if not obj:
                continue
            try:
                result = json.loads(obj.get("data", {}).get("result.json", ""))
            except ValueError:
                continue
            observed = dt.datetime.fromisoformat(str(result.get("observedAt", "")).replace("Z", "+00:00")) \
                if result.get("observedAt") else None
            if observed and now - observed <= dt.timedelta(minutes=30):
                results.append(result)
    return summarize(customer, load_declaration(customer), node_regions, results, now)


if __name__ == "__main__":
    if sys.argv[1:] == ["validate"]:
        print(json.dumps(validate(json.load(sys.stdin)), sort_keys=True))
    elif len(sys.argv) == 3 and sys.argv[1] == "collect":
        print(json.dumps(collect(sys.argv[2]), sort_keys=True))
    else:
        raise SystemExit("usage: network_report.py validate < report.json | collect <customer>")
