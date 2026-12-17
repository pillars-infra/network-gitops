"""Render private Re8ch inputs from the released Fabric chart, without applying."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import yaml

CHART = "34a88ab96625d179ff7884a1eea4dfaf0758e0072d642e93a52f0ab3f20120f0"
NAME = "advanced-fabric-live-events"
SINK = "http://re8ch-gateway-collector.observability-system.svc:4318/v1/logs"

# Count before sampling. Forward CPU loss notices independently of the packet cap.
FILTER = r"""
BEGIN { report = systime() }
/^CPU [0-9]+: Lost [0-9]+ events$/ { lost += $4; print; fflush(); next }
/^\{/ {
    now = systime()
    if (second != now) { second = now; used = 0 }
    seen++
    if (used++ < 5) { sent++; print; fflush() }
    if (now - report >= 30) {
        printf "observed=%.0f selected=%.0f sampled_out=%.0f cpu_lost=%.0f\n", seen, sent, seen-sent, lost > "/dev/stderr"
        fflush("/dev/stderr")
        report = now
    }
}
"""


def render(chart, nodes):
    if hashlib.sha256(chart.read_bytes()).hexdigest() != CHART:
        raise ValueError("expected rc.19")
    if not nodes or len(nodes) != len(set(nodes)) or not all(nodes):
        raise ValueError("supply unique approved hostnames")
    output = subprocess.check_output([
        "helm", "template", "live", str(chart), "-n", "kube-system",
        "--set", "advancedFabric.enabled=true",
        "--set", "advancedFabric.liveEvents.enabled=true",
        "--set", "advancedFabric.liveEvents.cluster=re8ch",
        "--set", "advancedFabric.liveEvents.otlpLogs=" + SINK,
    ])
    docs = [doc for doc in yaml.safe_load_all(output) if doc]
    script, = [doc["data"]["live_events.py"] for doc in docs
               if "live_events.py" in doc.get("data", {})]
    agent, = [doc["spec"]["template"]["spec"] for doc in docs
              if doc["kind"] == "DaemonSet" and doc["metadata"]["name"] == "advanced-fabric-agent"]
    containers = [c for c in agent["containers"] if c["name"] in ("monitor-source", "live-events")]
    source, exporter = containers
    source["args"][0] = source["args"][0].replace(
        "exec cilium-dbg", "cilium-dbg").replace(
        " > /events/stream", " | awk '" + FILTER + "' > /events/stream")
    for c, cpu in [(source, "500m"), (exporter, "100m")]:
        c["resources"] = {"requests": {"cpu": "20m", "memory": "32Mi"},
                          "limits": {"cpu": cpu, "memory": "128Mi"}}
    volumes = [v for v in agent["volumes"] if v["name"] in ("monitor-events", "monitor-socket")]
    volumes.append({"name": "runtime", "configMap": {"name": NAME}})
    labels = {"app.kubernetes.io/name": NAME}
    meta = {"name": NAME, "namespace": "kube-system", "labels": labels}
    pod = {
        "automountServiceAccountToken": False,
        "tolerations": [{"operator": "Exists", "effect": "NoSchedule"}],
        "securityContext": {"seccompProfile": {"type": "RuntimeDefault"}},
        "affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {
            "nodeSelectorTerms": [{"matchExpressions": [{
                "key": "kubernetes.io/hostname", "operator": "In", "values": sorted(nodes)
            }]}]}}},
        "containers": containers, "volumes": volumes,
    }
    return [
        {"apiVersion": "v1", "kind": "ConfigMap", "metadata": meta,
         "immutable": True, "data": {"live_events.py": script}},
        {"apiVersion": "apps/v1", "kind": "DaemonSet", "metadata": meta,
         "spec": {"selector": {"matchLabels": labels},
                  "template": {"metadata": {"labels": labels}, "spec": pod}}},
    ]


if __name__ == "__main__":
    print(json.dumps(render(Path(sys.argv[1]), sys.argv[2:])))
