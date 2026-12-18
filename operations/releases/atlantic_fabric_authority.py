"""Check the direct Atlantic executor without reading customer objects or credentials."""
import subprocess


def fabric_authority(runner=subprocess.run):
    checks = {
        "recordRead": ("get", "configmap/pillars-network-installation"),
        "ciliumRead": ("get", "daemonset.apps/cilium"),
        "ciliumConfigRead": ("get", "configmap/cilium-config"),
        "runtimeRead": ("get", "configmap/advanced-fabric-live-events"),
        "runtimePatch": ("patch", "configmap/advanced-fabric-live-events"),
        "collectorRead": ("get", "daemonset.apps/advanced-fabric-live-events"),
        "collectorPatch": ("patch", "daemonset.apps/advanced-fabric-live-events"),
        # Kubernetes authorizes collection POSTs without a resource name.
        "configMapCreate": ("create", "configmaps"),
        "daemonSetCreate": ("create", "daemonsets.apps"),
    }
    facts = {}
    for key, (verb, resource) in checks.items():
        try:
            response = runner(
                ["kubectl", "--request-timeout=5s", "auth", "can-i", verb, resource,
                 "--namespace", "kube-system"],
                capture_output=True, text=True, timeout=8, check=False,
            )
            facts[key] = {(0, "yes"): True, (1, "no"): False}.get(
                (response.returncode, response.stdout.strip()))
        except (OSError, subprocess.TimeoutExpired):
            facts[key] = None
    return facts
