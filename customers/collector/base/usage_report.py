#!/usr/bin/env python3
"""Declared, opt-in Pillars usage report.

Runs inside a customer cluster as a CronJob (stdlib only, in-cluster service
account). It reads exactly two things from the Kubernetes API, /version and the
node list, reduces them to coarse, non-identifying facts and writes the result
to ConfigMap pillars-usage/usage-report. Nothing leaves the cluster from here:
Pillars reads that ConfigMap later through its existing delivery identity, so
`kubectl get configmap -n pillars-usage usage-report -o yaml` shows the
customer exactly what is collected.

Collected (allowlist, enforced by validate()):
  pillarsVersion        declared by the installer, not discovered
  kubernetes.minor      e.g. "1.33"           (no patch level)
  kubernetes.distribution  k3s | rke2 | eks | gke | aks | other
  platform.provider     providerID scheme only, e.g. "hcloud" (no instance ID)
  platform.architectures  e.g. ["amd64"]
  scale.nodes           bucket: 1 | 2-3 | 4-10 | 11-50 | 51-200 | 201+
  observedHour          truncated to the hour
Never collected: names, IPs, labels, namespaces, workloads, secrets, events.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import ssl
import sys
import urllib.request

API_VERSION = "usage.pillars-infra.github.io/v1"
NAMESPACE = "pillars-usage"
CONFIGMAP = "usage-report"
SA = "/var/run/secrets/kubernetes.io/serviceaccount"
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
    return f"v{report['pillarsVersion']} · k8s {k['minor']}{dist} · {report['scale']['nodes']} nodes"


def _api(method: str, path: str, body: dict | None = None) -> dict:
    host = os.environ["KUBERNETES_SERVICE_HOST"]
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    token = open(f"{SA}/token").read().strip()
    context = ssl.create_default_context(cafile=f"{SA}/ca.crt")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/apply-patch+yaml"
    request = urllib.request.Request(f"https://{host}:{port}{path}", data=data,
                                     headers=headers, method=method)
    with urllib.request.urlopen(request, context=context, timeout=20) as response:
        return json.load(response)


def collect() -> dict:
    version = _api("GET", "/version")
    nodes, cont = [], ""
    while True:
        page = _api("GET", "/api/v1/nodes?limit=500" + (f"&continue={cont}" if cont else ""))
        nodes += page.get("items", [])
        cont = page.get("metadata", {}).get("continue", "")
        if not cont:
            break
    report = validate(summarize(version, nodes, os.environ.get("PILLARS_VERSION", "unknown"),
                                os.environ["PILLARS_CUSTOMER"], dt.datetime.now(dt.timezone.utc)))
    configmap = {"apiVersion": "v1", "kind": "ConfigMap",
                 "metadata": {"name": CONFIGMAP, "namespace": NAMESPACE},
                 "data": {"report.json": json.dumps(report, sort_keys=True)}}
    _api("PATCH", f"/api/v1/namespaces/{NAMESPACE}/configmaps/{CONFIGMAP}"
         "?fieldManager=pillars-usage-collector&force=true", configmap)
    return report


if __name__ == "__main__":
    if sys.argv[1:] == ["validate"]:
        print(json.dumps(validate(json.load(sys.stdin)), sort_keys=True))
    else:
        print(json.dumps(collect(), sort_keys=True))
