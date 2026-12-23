#!/usr/bin/env python3
"""Build time only: bind a released edge-node chart into the installation catalog.

Use: add_edge_node.py node-vX.Y.Z   (needs helm and a signed-in gh)
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[1] / "release"
SOURCE = ROOT / "catalog-source"
REPOSITORY = "https://github.com/pillars-infra/among-clusters"
NAMESPACE = "pillars-system"
# Values that stand in for the owner's answers, and the setting each one takes.
ANSWERS = {
    NAMESPACE: "installation.namespace",
    "pillars-trust-placeholder.invalid": "outside.trustDomain",
    "pillars-node-placeholder": "outside.machine",
    "192.0.2.254": "outside.address",
    "pillars-pages-placeholder.invalid": "outside.pagesDomain",
    "pillars-issuer-placeholder": "outside.clusterIssuer",
}
SETTINGS = {
    "outside.trustDomain": "Permanent name of this network. Changing it means inviting every computer again",
    "outside.machine": "Name of the machine with a public address, from its kubernetes.io/hostname label",
    "outside.address": "Public address of that machine, without a port. Port 8449 must be open for UDP and TCP",
    "outside.pagesDomain": "A domain that holds nothing else, such as share.example.com. Point *.DOMAIN at the machine",
    "outside.clusterIssuer": "cert-manager ClusterIssuer that can validate that domain by DNS",
}


def sha(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def bindings(resource, document):
    def walk(value, path):
        if isinstance(value, dict):
            for key, item in value.items():
                yield from walk(item, path + [str(key)])
        elif isinstance(value, list):
            for index, item in enumerate(value):
                yield from walk(item, path + [str(index)])
        elif isinstance(value, str) and any(mark in value for mark in ANSWERS):
            binding = {"resourceId": resource, "expectedBase": value,
                       "jsonPointer": "/" + "/".join(part.replace("~", "~0").replace("/", "~1") for part in path)}
            if value in ANSWERS:
                yield {"input": ANSWERS[value], **binding}
            else:
                template = value
                for mark, setting in ANSWERS.items():
                    template = template.replace(mark, "${" + setting + "}")
                yield {"input": next(ANSWERS[mark] for mark in ANSWERS if mark in value), **binding, "template": template}
    return list(walk(document, []))


def bundle(rendered):
    documents = [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE}}]
    documents += [document for document in yaml.safe_load_all(rendered) if document]
    result = {"schemaVersion": 1, "componentId": "edge-node", "resources": [], "bindings": [],
              "healthChecks": [], "excludedHelmResources": []}
    for document in documents:
        kind, metadata = document["kind"], document["metadata"]
        if kind != "Namespace":
            metadata.setdefault("namespace", NAMESPACE)
        metadata.get("annotations", {}).pop("helm.sh/resource-policy", None)
        if "app.kubernetes.io/managed-by" in metadata.get("labels", {}):
            metadata["labels"]["app.kubernetes.io/managed-by"] = "pillars-infra"
        # The volume holds the register of computers and the key that signs them.
        keep = kind in ("Namespace", "PersistentVolumeClaim")
        name = f"{document['apiVersion']}/{kind}/{metadata.get('namespace', '')}/{metadata['name']}"
        result["resources"].append({"resourceId": name, "ownership": "init-once" if keep else "infra-managed",
                                    "stage": "apply", "retainOnUninstall": keep, "document": document})
        result["bindings"] += bindings(name, document)
        if kind == "Deployment":
            result["healthChecks"].append({"kind": "deployment-ready", "resourceId": name, "timeoutSeconds": 300})
    return result


def main(tag):
    with tempfile.TemporaryDirectory() as folder:
        chart = Path(folder) / f"edge-node-{tag.removeprefix('node-v')}.tgz"
        for name in ("delivery-manifest.json", chart.name):
            subprocess.run(["curl", "-fsSL", "-o", str(Path(folder) / name),
                            f"{REPOSITORY}/releases/download/{tag}/{name}"], check=True)
        raw = (Path(folder) / "delivery-manifest.json").read_bytes()
        manifest = json.loads(raw)
        if manifest["release"] != tag or manifest["files"][chart.name] != sha(chart.read_bytes()):
            raise SystemExit("the chart does not match its release manifest")
        values = {"trustDomain": "pillars-trust-placeholder.invalid",
                  "machine": {"name": "pillars-node-placeholder", "address": "192.0.2.254"},
                  "networkAccess": {"enabled": True},
                  "pages": {"enabled": True, "domain": "pillars-pages-placeholder.invalid",
                            "tls": {"clusterIssuer": "pillars-issuer-placeholder"}}}
        rendered = subprocess.run(["helm", "template", "outside-computers", str(chart), "-n", NAMESPACE, "-f", "-"],
                                  input=json.dumps(values).encode(), check=True, capture_output=True).stdout
        helm = subprocess.check_output(["helm", "version", "--short"], text=True).strip()
        chart_sha = sha(chart.read_bytes())
    data = (json.dumps(bundle(rendered), indent=2) + "\n").encode()
    (SOURCE / "edge-node.bundle.json").write_bytes(data)
    (SOURCE / "manifests" / f"among-clusters-{tag}.json").write_bytes(raw)

    sources = json.loads((SOURCE / "source-lock.json").read_text())
    sources["componentSources"] = [entry for entry in sources["componentSources"]
                                   if not entry["release"].startswith("node-v")]
    sources["componentSources"].append({
        "repository": REPOSITORY, "sourceCommit": manifest["sourceCommit"], "release": tag,
        "manifestURL": f"{REPOSITORY}/releases/download/{tag}/delivery-manifest.json",
        "manifestSHA256": hashlib.sha256(raw).hexdigest(), "images": manifest["images"]})
    (SOURCE / "source-lock.json").write_text(json.dumps(sources, indent=2) + "\n")

    lock = json.loads((SOURCE / "lock.json").read_text())
    base = f"https://github.com/pillars-infra/network-gitops/releases/download/{sources['candidate']}"
    lock["components"] = [entry for entry in lock["components"] if entry["componentId"] != "edge-node"]
    lock["components"].append({
        "componentId": "edge-node", "requires": ["cilium"], "bundleSha256": sha(data),
        "source": {"chartPath": "charts/edge-node", "sourceCommit": manifest["sourceCommit"],
                   "chartSHA256": chart_sha, "renderer": {"version": helm}, "imageScope": "public pinned candidate"},
        "bundleUrl": f"{base}/edge-node.bundle.json"})
    lock["profiles"] = [entry for entry in lock["profiles"] if entry["profileId"] != "outside-computers"]
    lock["profiles"].append({
        "profileId": "outside-computers", "name": "Outside computers: share from a computer, open as a visitor",
        "componentIds": ["cilium", "edge-node"],
        "settingsSchema": {"type": "object", "additionalProperties": False, "required": list(SETTINGS),
                           "properties": {name: {"type": "string", "description": text}
                                          for name, text in SETTINGS.items()}}})
    (SOURCE / "lock.json").write_text(json.dumps(lock, indent=2) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
