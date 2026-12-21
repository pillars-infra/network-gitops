"""Build a PublicEdge service.register plan request without submitting it."""
import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

PREFIX = "networking.re8ch.com/"
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def plan(service, binding, now):
    require(service.get("apiVersion") == "v1" and service.get("kind") == "Service", "expected v1 Service")
    metadata = service["metadata"]
    annotations = metadata.get("annotations") or {}
    visibility = annotations.get(PREFIX + "visibility", "internal")
    if visibility == "internal":
        return None
    require(visibility == "public", "unknown visibility")
    spec = service["spec"]
    require(spec.get("type", "ClusterIP") == "ClusterIP" and spec.get("clusterIP") != "None"
            and spec.get("selector") and not spec.get("externalIPs"), "expected selected ClusterIP backend")
    require(binding["expiresAt"] and datetime.fromisoformat(binding["expiresAt"].replace("Z", "+00:00")) > now,
            "expired binding")
    for field in ("uid", "namespace", "name", "resourceVersion"):
        require(isinstance(metadata.get(field), str) and metadata[field] and metadata[field] == binding["service"][field],
                "service identity or revision mismatch")
    ports = spec["ports"]
    selected = annotations.get(PREFIX + "public-port")
    if selected is not None:
        require(isinstance(selected, str) and LABEL.fullmatch(selected), "invalid public port")
        ports = [p for p in ports if p.get("name") == selected]
    require(len(ports) == 1, "select exactly one port")
    port = ports[0]
    require(port.get("protocol", "TCP") == "TCP" and port.get("appProtocol") in ("http", "https")
            and port["appProtocol"] == binding["appProtocol"] and type(port["port"]) is int
            and 1 <= port["port"] <= 65535 and port["port"] == binding["port"], "port or protocol mismatch")
    host = binding["domain"].lower().removesuffix(".")
    require(len(host) <= 253 and "." in host and all(LABEL.fullmatch(x) for x in host.split(".")), "invalid domain")
    path = annotations.get(PREFIX + "probe-path", "/healthz")
    require(path in binding["probePaths"] and isinstance(path, str) and len(path) <= 4096
            and re.fullmatch(r"/[a-zA-Z0-9_./-]*", path) and "//" not in path
            and not set(path.split("/")) & {"..", "."}, "unapproved probe path")
    target = {k: binding["target"][k] for k in ("uid", "revision")}
    definition = {"service": binding["backend"], "class": binding["class"]}
    for value in [*target.values(), *definition.values()]:
        require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,256}", value), "invalid policy identifier")
    definition.update(probePath=path, acceptedStatuses=[200])
    return {"action": "service.register", "target": target, "parameters": {"domain": host, "definition": definition}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", type=Path)
    parser.add_argument("binding", type=Path)
    args = parser.parse_args()
    try:
        request = plan(json.loads(args.service.read_text()), json.loads(args.binding.read_text()), datetime.now(timezone.utc))
    except (KeyError, TypeError, ValueError, AttributeError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(request, sort_keys=True))
