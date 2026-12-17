"""Check only the Cilium configuration, never claim observed packet delivery."""

import json
import sys

EXPECTED = {
    "monitor-aggregation": "none",
    "bpf-events-drop-enabled": "true",
    "bpf-events-trace-enabled": "true",
    "enable-hubble": "true",
}


def mismatches(cm):
    if not isinstance(cm, dict) or cm.get("kind") != "ConfigMap":
        return ["kind"]
    metadata = cm.get("metadata")
    if not isinstance(metadata, dict) or (
        metadata.get("namespace"),
        metadata.get("name"),
    ) != ("kube-system", "cilium-config"):
        return ["target"]
    data = cm.get("data")
    if not isinstance(data, dict):
        return ["data"]
    return [key for key, value in EXPECTED.items() if data.get(key) != value]


if __name__ == "__main__":
    try:
        errors = mismatches(json.load(sys.stdin))
    except ValueError:
        errors = ["invalid-json"]
    print(
        json.dumps(
            {
                "configurationMatches": not errors,
                "mismatches": errors,
                "packetDelivery": "not_verified",
            }
        )
    )
    sys.exit(int(bool(errors)))
