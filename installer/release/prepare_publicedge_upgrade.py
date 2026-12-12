"""Prepare one private customer recipe transition. Never contacts a cluster."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path

MANIFEST = "46d36602cec06caa4196b995a174750c09831c8c380cee91f9b240bf69d6078a"
BASE = "ghcr.io/public-edge/public-edge-manager@sha256:7681129722c6b11a8922b8ee6207e9232ba83bd2a1b4ab1ca6c7a2340356cfb2"
WORKLOADS = {
    "public-edge-manager": ("DaemonSet", "manager"),
    "public-edge-manager-redirector": ("DaemonSet", "redirector"),
    "public-edge-manager-cli": ("Deployment", "cli"),
    "public-edge-manager-controller": ("Deployment", "controller"),
    "public-edge-manager-globalping": ("Deployment", "observer"),
    "public-edge-manager-hidden-primary": ("Deployment", "hidden-primary"),
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def prepare(recipe, target, manifest):
    require(hashlib.sha256(manifest).hexdigest() == MANIFEST, "unreviewed release manifest")
    image, = [a["reference"] for a in json.loads(manifest)["artifacts"] if a["id"] == "controller-image"]
    require(target and recipe["targetUID"] == target and recipe["kind"] == "CustomerNetworkRecipe"
            and recipe["schemaVersion"] == 1 and recipe["fieldManager"] == "pillars-installer", "wrong baseline")
    candidate = copy.deepcopy(recipe)
    selected = {}
    amendment = False
    for item in candidate["resources"]:
        doc = item["document"]
        name = doc["metadata"]["name"]
        if name not in WORKLOADS or doc["metadata"].get("namespace") != "regional-routing":
            continue
        kind, container = WORKLOADS[name]
        if doc["kind"] != kind:
            continue
        require(name not in selected and doc["apiVersion"] == "apps/v1" and
                item["path"] == f"/apis/apps/v1/namespaces/regional-routing/{kind.lower()}s/{name}"
                and item["ownership"] == "infra-managed" and item["retain"] is False, "ambiguous ownership")
        index, = [i for i,c in enumerate(doc["spec"]["template"]["spec"]["containers"]) if c["name"] == container]
        c = doc["spec"]["template"]["spec"]["containers"][index]
        require(c["image"] == BASE, "baseline changed; replan")
        pointer = f"/spec/template/spec/containers/{index}/image"
        if pointer not in item["upgradePointers"]:
            amendment = True
            item["upgradePointers"].append(pointer)
        selected[name] = c
    require(selected.keys() == WORKLOADS.keys(), "incomplete workload inventory")
    if amendment:
        return "policy-only", candidate
    for c in selected.values():
        c["image"] = image
    return "image-only", candidate


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--target-uid", required=True)
    args = parser.parse_args()
    phase, candidate = prepare(json.loads(args.baseline.read_bytes()), args.target_uid, args.manifest.read_bytes())
    data = json.dumps(candidate, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    with os.fdopen(os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(data)
    print(json.dumps({"phase": phase, "workloads": len(WORKLOADS), "fileSHA256": hashlib.sha256(data).hexdigest()}))
