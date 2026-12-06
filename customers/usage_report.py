#!/usr/bin/env python3
"""Declared, opt-in Pillars usage report.

Emitted at lifecycle events (each delivery/reconcile, installation) rather than
by an agent in the customer cluster. For managed customers the delivery
workflow already holds an OIDC identity for the cluster; with the customer's
opt-in grant (`list nodes`, `get /version`) it reads those two endpoints and
reduces them here to coarse, non-identifying facts. The same JSON is the
webhook payload contract for installer-driven reports.

Reported (allowlist, enforced by validate()):
  pillarsVersion           Pillars delivery revision or installer version
  kubernetes.minor         e.g. "1.33"           (no patch level)
  kubernetes.distribution  k3s | rke2 | eks | gke | aks | other
  platform.provider        providerID scheme only, e.g. "hcloud" (no instance ID)
  platform.architectures   e.g. ["amd64"]
  scale.nodes              bucket: 1 | 2-3 | 4-10 | 11-50 | 51-200 | 201+
  observedHour             truncated to the hour
Never reported: names, IPs, labels, namespaces, workloads, secrets, events.
"""
from __future__ import annotations

import datetime as dt
import json
import argparse
import re
import subprocess
import sys

API_VERSION = "usage.pillars-infra.github.io/v1"
BUCKETS = ((1, "1"), (3, "2-3"), (10, "4-10"), (50, "11-50"), (200, "51-200"))
DISTRIBUTIONS = ("k3s", "rke2", "eks", "gke", "aks", "other")
KNOWN_PROVIDERS = {"aws", "gce", "azure", "hcloud", "digitalocean", "openstack",
                   "vsphere", "linode", "oci", "kind", "k3s", "rke2"}
KNOWN_ARCH = {"amd64", "arm64", "arm", "ppc64le", "s390x", "riscv64"}


def node_bucket(count: int) -> str:
    for limit, label in BUCKETS:
        if count <= limit:
            return label
    return "201+"


def distribution(git_version: str) -> str:
    for marker, name in (("k3s", "k3s"), ("rke2", "rke2"), ("eks", "eks"), ("gke", "gke")):
        if marker in git_version:
            return name
    return "other"


def summarize(version: dict, nodes: list[dict], pillars_version: str, customer: str,
              now: dt.datetime) -> dict:
    git_version = str(version.get("gitVersion", ""))
    match = re.match(r"v?(\d+)\.(\d+)", git_version)
    minor = f"{match.group(1)}.{match.group(2)}" if match else "unknown"
    dist = distribution(git_version)
    providers, arches = set(), set()
    for node in nodes:
        scheme = str(node.get("spec", {}).get("providerID", "")).split("://", 1)[0].lower()
        providers.add(scheme if scheme in KNOWN_PROVIDERS else "other")
        arch = node.get("status", {}).get("nodeInfo", {}).get("architecture", "")
        arches.add(arch if arch in KNOWN_ARCH else "other")
    if dist == "other" and providers == {"azure"}:
        dist = "aks"
    provider = providers.pop() if len(providers) == 1 else ("mixed" if providers else "unknown")
    return {
        "apiVersion": API_VERSION,
        "customer": customer,
        "pillarsVersion": pillars_version,
        "kubernetes": {"minor": minor, "distribution": dist},
        "platform": {"provider": provider, "architectures": sorted(arches)},
        "scale": {"nodes": node_bucket(len(nodes)) if nodes else "0"},
        "observedHour": now.replace(minute=0, second=0, microsecond=0)
        .strftime("%Y-%m-%dT%H:00Z"),
    }


def validate(report: dict) -> dict:
    """Reject anything outside the declared allowlist (also used by the reader)."""
    def exact(obj, keys, where):
        if not isinstance(obj, dict) or set(obj) != set(keys):
            raise ValueError(f"{where}: expected exactly {sorted(keys)}")
    exact(report, {"apiVersion", "customer", "pillarsVersion", "kubernetes", "platform",
                   "scale", "observedHour"}, "report")
    exact(report["kubernetes"], {"minor", "distribution"}, "kubernetes")
    exact(report["platform"], {"provider", "architectures"}, "platform")
    exact(report["scale"], {"nodes"}, "scale")
    checks = [
        (report["apiVersion"] == API_VERSION, "apiVersion"),
        (re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", str(report["customer"])), "customer"),
        (re.fullmatch(r"[0-9A-Za-z.+-]{1,40}", str(report["pillarsVersion"])), "pillarsVersion"),
        (re.fullmatch(r"\d{1,2}\.\d{1,3}|unknown", str(report["kubernetes"]["minor"])), "minor"),
        (report["kubernetes"]["distribution"] in DISTRIBUTIONS, "distribution"),
        (report["platform"]["provider"] in KNOWN_PROVIDERS | {"other", "mixed", "unknown"},
         "provider"),
        (isinstance(report["platform"]["architectures"], list)
         and set(report["platform"]["architectures"]) <= KNOWN_ARCH | {"other"}, "architectures"),
        (report["scale"]["nodes"] in {"0", "201+"} | {label for _, label in BUCKETS}, "nodes"),
        (re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:00Z", str(report["observedHour"])), "observedHour"),
    ]
    for ok, field in checks:
        if not ok:
            raise ValueError(f"invalid {field}")
    return report


def badge_message(report: dict) -> str:
    k = report["kubernetes"]
    dist = "" if k["distribution"] == "other" else f" {k['distribution']}"
    version = report["pillarsVersion"]
    version = f"v{version}" if version[:1].isdigit() else version
    return f"{version} · k8s {k['minor']}{dist} · {report['scale']['nodes']} nodes"


def collect(customer: str, pillars_version: str) -> dict:
    """Read /version and the node list with the current KUBECONFIG and return
    only the coarse summary. Raw API output stays in this process's memory and
    is never printed, logged or written to disk."""
    def kubectl(*args: str) -> dict:
        result = subprocess.run(["kubectl", "--request-timeout=15s", *args],
                                capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise RuntimeError(f"kubectl {args[0]} failed (exit {result.returncode})")
        return json.loads(result.stdout)
    version = kubectl("get", "--raw=/version")
    nodes = kubectl("get", "nodes", "--chunk-size=500", "-o", "json").get("items", [])
    return validate(summarize(version, nodes, pillars_version, customer,
                              dt.datetime.now(dt.timezone.utc)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate", help="validate a report on stdin")
    collect_args = sub.add_parser("collect", help="summarize the cluster in KUBECONFIG")
    collect_args.add_argument("--customer", required=True)
    collect_args.add_argument("--pillars-version", required=True)
    args = parser.parse_args()
    if args.command == "validate":
        report = validate(json.load(sys.stdin))
    else:
        report = collect(args.customer, args.pillars_version)
    print(json.dumps(report, sort_keys=True))
