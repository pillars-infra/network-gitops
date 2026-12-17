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
        "--set", "advancedFabric.liveEvents.vmImport=http://vmagent-re8ch.observability-system.svc:8429/api/v1/import/prometheus",
    ])
    docs = [doc for doc in yaml.safe_load_all(output) if doc]
    script, = [doc["data"]["live_events.py"] for doc in docs
               if "live_events.py" in doc.get("data", {})]
    agent, = [doc["spec"]["template"]["spec"] for doc in docs
              if doc["kind"] == "DaemonSet" and doc["metadata"]["name"] == "advanced-fabric-agent"]
    containers = [c for c in agent["containers"] if c["name"] in ("monitor-source", "live-events")]
    if [c["name"] for c in containers] != ["monitor-source", "live-events"]:
        raise ValueError("expected both release containers")
    for c in containers:
        c["resources"] = {"requests": {"cpu": "100m", "memory": "64Mi"}}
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
