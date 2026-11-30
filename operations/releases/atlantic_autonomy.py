"""Report Atlantic routes that must be retired after public replacements pass."""
import json
from pathlib import Path

import yaml


def violations(manifest):
    findings = []
    for obj in yaml.safe_load_all(manifest):
        if not obj or obj.get("kind") != "Deployment":
            continue
        if obj["metadata"]["name"] != "among-clusters-gateway":
            continue
        for container in obj["spec"]["template"]["spec"]["containers"]:
            env = {item["name"]: item.get("value", "") for item in container.get("env", [])}
            for direction in ("EXPORTS_JSON", "IMPORTS_JSON"):
                for route in json.loads(env.get(direction, "[]")):
                    findings.append({"direction": direction, "identity": route["serviceIdentity"],
                                     "target": route.get("target", route.get("listen")),
                                     "requiredReplacement": "cluster-specific API" if "kubernetes" in route["serviceIdentity"] else "public domain"})
            if env.get("EXPORTS_FILE"):
                findings.append({"direction": "EXPORTS_FILE", "target": env["EXPORTS_FILE"],
                                 "requiredReplacement": "control-only export validation"})
    return findings


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    manifest = root / "releases/networking-native-atlantic-among-clusters/resources.yaml"
    print(json.dumps({"cluster": "re8ch-atlantic", "violations": violations(manifest.read_text())}, indent=2))
