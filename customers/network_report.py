#!/usr/bin/env python3
"""Declared, opt-in Pillars network report for the public network view.

Runs in the reporting workflow with the customer's dedicated read-only OIDC
identity. The customer's opt-in grant adds only `get` on the proxy of ONE
metrics Service. Through it this module runs a FIXED set of PromQL range
queries (QUERIES below; nothing else is accepted), joins nodes to the
customer's declared sites in memory, and reduces everything to city-level
site-to-site hourly series.

Reported (allowlist, enforced by validate()):
  sites[]   id, city, lat/lng rounded to 1 degree, node-count bucket, role
            (all declared publicly in customers.json; node membership is a
            masked environment secret and never leaves memory)
  links[]   from/to site ids with hourly p50/p95 latency (ms) and
            reachability (1 - probe loss)
  history   the same series aggregated over all links, whole UTC hours, <=168
Never reported: node names, IPs, namespaces, labels, per-probe samples,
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
import urllib.parse

API_VERSION = "network.pillars-infra.github.io/v1"
HOURS = 168
BUCKETS = ((3, "1-3"), (10, "4-10"), (50, "11-50"))
ROLES = {"gateway", "control", "worker"}
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
CITY = re.compile(r"[\w .,'-]{1,40}")
HOUR = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:00Z")

# The only queries this reporter can run. Path metrics come from Advanced
# Fabric node-measurement (advanced_fabric_path_rtt_ms / _path_loss_ratio).
QUERIES = {
    "p50Ms": 'avg by (node, target_node) (avg_over_time(advanced_fabric_path_rtt_ms{quantile="0.5"}[1h]))',
    "p95Ms": 'avg by (node, target_node) (max_over_time(advanced_fabric_path_rtt_ms{quantile="0.95"}[1h]))',
    "loss": 'avg by (node, target_node) (avg_over_time(advanced_fabric_path_loss_ratio[1h]))',
}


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


def summarize(customer: str, declared_sites: list[dict], membership: dict[str, str],
              results: dict[str, list[dict]], now: dt.datetime) -> dict:
    """Pure reduction from query results to the public document.

    membership maps node name -> declared site id. Unmapped nodes are dropped.
    Paths inside one site are dropped (the globe draws site-to-site arcs).
    Per hour, a site pair's value is the median over its node pairs.
    """
    hours = hours_until(now)
    index = {hour: i for i, hour in enumerate(hours)}
    sites = {s["id"]: s for s in declared_sites}
    members: dict[str, int] = {}
    for node, site in membership.items():
        if site in sites:
            members[site] = members.get(site, 0) + 1
    samples: dict[tuple[str, str], dict[str, list[list[float]]]] = {}
    for key in ("p50Ms", "p95Ms", "loss"):
        for row in results.get(key, []):
            labels = row.get("metric", {})
            a, b = membership.get(labels.get("node")), membership.get(labels.get("target_node"))
            if a not in sites or b not in sites or a == b:
                continue
            pair = tuple(sorted((a, b)))
            slot = samples.setdefault(pair, {k: [[] for _ in hours] for k in ("p50Ms", "p95Ms", "loss")})
            for stamp, value in row.get("values", []):
                hour = dt.datetime.fromtimestamp(float(stamp), dt.timezone.utc).strftime("%Y-%m-%dT%H:00Z")
                number = float(value)
                if hour in index and math.isfinite(number) and number >= 0:
                    slot[key][index[hour]].append(number)
    med = lambda rows: statistics.median(rows) if rows else None  # noqa: E731
    links = []
    for (a, b), slot in sorted(samples.items()):
        p50 = [_round(med(v), 1) for v in slot["p50Ms"]]
        if all(v is None for v in p50):
            continue
        loss = [med(v) for v in slot["loss"]]
        links.append({"from": a, "to": b, "history": {
            "p50Ms": p50,
            "p95Ms": [_round(med(v), 1) for v in slot["p95Ms"]],
            "reachability": [None if v is None else _round(max(0.0, min(1.0, 1 - v)), 4) for v in loss],
        }})
    used = {s for link in links for s in (link["from"], link["to"])}
    public_sites = [{
        "id": s["id"], "city": s["city"], "lat": round(float(s["lat"])), "lng": round(float(s["lng"])),
        "nodes": node_bucket(members.get(s["id"], 1)), "role": s["role"],
    } for s in declared_sites if s["id"] in used]

    def across(key, digits):
        out = []
        for i in range(len(hours)):
            values = [link["history"][key][i] for link in links if link["history"][key][i] is not None]
            out.append(_round(statistics.median(values), digits) if values else None)
        return out

    return validate({
        "apiVersion": API_VERSION,
        "customer": customer,
        "observedHour": hours[-1],
        "sites": public_sites,
        "links": links,
        "history": {"t": hours, "p50Ms": across("p50Ms", 1), "p95Ms": across("p95Ms", 1),
                    "reachability": across("reachability", 4)},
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
    """Run QUERIES through the granted Service proxy with the current KUBECONFIG.
    Raw responses and node membership stay in memory; only the reduced,
    validated report is returned."""
    now = now or dt.datetime.now(dt.timezone.utc)
    service = os.environ["CUSTOMER_METRICS_SERVICE"]      # namespace/name:port
    prefix = os.environ.get("CUSTOMER_METRICS_PATH", "")  # e.g. /select/0/prometheus
    membership = json.loads(os.environ["CUSTOMER_NETWORK_SITES"])  # {node: site}
    match = re.fullmatch(r"([a-z0-9-]{1,63})/([a-z0-9-]{1,63}):(\d{1,5})", service)
    if not match or not re.fullmatch(r"(/[A-Za-z0-9_.-]+)*", prefix):
        raise ValueError("invalid metrics service declaration")
    namespace, name, port = match.groups()
    end = now.replace(minute=0, second=0, microsecond=0)
    start = end - dt.timedelta(hours=HOURS - 1)
    results = {}
    for key, expr in QUERIES.items():
        query = urllib.parse.urlencode({"query": expr, "start": int(start.timestamp()),
                                        "end": int(end.timestamp()), "step": "3600"})
        path = (f"/api/v1/namespaces/{namespace}/services/{name}:{port}/proxy"
                f"{prefix}/api/v1/query_range?{query}")
        result = subprocess.run(["kubectl", "--request-timeout=30s", "get", f"--raw={path}"],
                                capture_output=True, text=True, timeout=60)
        if result.returncode:
            raise RuntimeError(f"metrics query {key} failed (exit {result.returncode})")
        body = json.loads(result.stdout)
        if body.get("status") != "success":
            raise RuntimeError(f"metrics query {key} rejected")
        results[key] = body["data"]["result"]
    return summarize(customer, load_declaration(customer), membership, results, now)


if __name__ == "__main__":
    if sys.argv[1:] == ["validate"]:
        print(json.dumps(validate(json.load(sys.stdin)), sort_keys=True))
    elif len(sys.argv) == 3 and sys.argv[1] == "collect":
        print(json.dumps(collect(sys.argv[2]), sort_keys=True))
    else:
        raise SystemExit("usage: network_report.py validate < report.json | collect <customer>")
