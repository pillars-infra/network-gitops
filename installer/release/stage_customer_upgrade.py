"""Prepare one customer-owned artifact revision offline, preserving mount paths."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile

from prepare_publicedge_upgrade import prepare, require


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode()


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def verify_record(config, recipe, catalog_bytes, receipt):
    # The authority supplies a fresh committed receipt, never a pending plan.
    customer = config["customer"]
    record = customer["record"]
    target = customer["targetUID"]
    meta = receipt["metadata"]
    annotations = meta["annotations"]
    live = json.loads(receipt["data"]["installation.json"])
    require(receipt["kind"] == "ConfigMap" and meta["namespace"] == record["namespace"]
            and meta["name"] == record["name"] and meta["uid"] == record["uid"]
            and annotations["infra.pillars.io/installation"] == target
            and annotations["infra.pillars.io/managed-by"] == "pillars-installer"
            and live["fieldManager"] == "pillars-installer" and live["state"] == "ready"
            and live["schemaVersion"] == 1 and live["mode"] == "customer"
            and live["catalogSha256"] == customer["catalogSha256"], "wrong native record")
    baseline = encode(recipe)
    catalog = json.loads(catalog_bytes)
    require(config["profile"] == catalog["profile"] == "customer" and
            catalog["schemaVersion"] == 1 and record["namespace"] == "kube-system" and
            record["name"] == "pillars-network-installation" and
            record["uid"] and
            target == live["targetUID"] and live["runtimeReceipt"]["outcome"] == "applied",
            "uncommitted or wrong installation")
    require(digest(baseline) == customer["recipeSha256"] == catalog["recipeSha256"]
            == live["recipeSha256"] and digest(catalog_bytes) == customer["catalogSha256"],
            "artifact commitment mismatch")
    return catalog


def prepare_notifications(recipe, target, manifest):
    from copy import deepcopy
    require(hashlib.sha256(manifest).hexdigest() ==
            "f50424e2ab4c797d64d751492ac68218e8b80ece527fe86441155b4ef1da1772",
            "unreviewed packet notification profile")
    require(target and recipe["targetUID"] == target and recipe["schemaVersion"] == 1
            and recipe["kind"] == "CustomerNetworkRecipe"
            and recipe["fieldManager"] == "pillars-installer", "wrong customer baseline")
    candidate = deepcopy(recipe)
    item, = [r for r in candidate["resources"]
             if r["path"] == "/api/v1/namespaces/kube-system/configmaps/cilium-config"]
    doc = item["document"]
    require(item["ownership"] == "infra-managed" and item["expectedUID"]
            and item["retain"] is False and doc["kind"] == "ConfigMap"
            and doc["apiVersion"] == "v1" and doc["metadata"]["name"] == "cilium-config"
            and doc["metadata"]["namespace"] == "kube-system", "unexpected Cilium owner or object")
    require(doc["data"]["monitor-aggregation"] == "medium"
            and all(doc["data"].get(key) == "true" for key in
                    ("bpf-events-drop-enabled", "bpf-events-trace-enabled", "enable-hubble")),
            "Cilium observation baseline changed")
    pointer = "/data/monitor-aggregation"
    if pointer not in item["upgradePointers"]:
        item["upgradePointers"].append(pointer)
        return "policy-only", candidate
    doc["data"]["monitor-aggregation"] = "none"
    return "aggregation-only", candidate


def stage(config, recipe, catalog_bytes, receipt, manifest, transition=prepare):
    catalog = verify_record(config, recipe, catalog_bytes, receipt)
    return successor(config, recipe, catalog, manifest, transition)


def successor(config, recipe, catalog, manifest, transition):
    customer = config["customer"]
    baseline = encode(recipe)
    phase, candidate = transition(recipe, customer["targetUID"], manifest)
    updated = encode(candidate)
    new_sha = digest(updated)
    new_catalog = encode(dict(catalog, recipeSha256=new_sha))
    new_customer = dict(customer, recipeSha256=new_sha, catalogSha256=digest(new_catalog))
    return phase, {"recipe.json": updated, "baseline-recipe.json": baseline,
                   "catalog.json": new_catalog, "config.json": encode(dict(config, customer=new_customer))}


def mount_revision(files, installation):
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", installation), "invalid installation")
    cfg = json.loads(files["config.json"])
    customer = cfg["customer"]
    root = Path(customer["recipeFile"]).parent
    require(root.is_absolute() and ".." not in root.parts, "invalid mount root")
    revision = digest(files["recipe.json"])[7:]
    directory = root / "revisions" / installation / revision
    for field, name in (("recipeFile", "recipe.json"), ("baselineRecipeFile", "baseline-recipe.json"),
                        ("catalogFile", "catalog.json")):
        require(Path(customer[field]).parent == root, "inconsistent artifact mount")
        customer[field] = str(directory / name)
    return dict(files, **{"config.json": encode(cfg)})


def promote(config, recipe, catalog_bytes, receipt, manifest, revision, transition=prepare):
    # Recompute the exact successor from the active baseline, never trust staged input.
    customer = config["customer"]
    require(digest(encode(recipe)) == customer["recipeSha256"] and
            digest(catalog_bytes) == customer["catalogSha256"], "active artifacts changed")
    catalog = json.loads(catalog_bytes)
    require(catalog["recipeSha256"] == customer["recipeSha256"], "invalid active catalog")
    phase, files = successor(config, recipe, catalog, manifest, transition)
    require(digest(files["recipe.json"]) == "sha256:" + revision, "unreviewed revision")
    verify_record(json.loads(files["config.json"]), json.loads(files["recipe.json"]),
                  files["catalog.json"], receipt)
    return phase, files


def publish(root, files):
    root = Path(tempfile.mkdtemp(prefix="pending-", dir=root))
    try:
        for name, data in files.items():
            with os.fdopen(os.open(root / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                f.write(data)
    except BaseException:
        for path in root.iterdir():
            path.unlink()
        root.rmdir()
        raise
    return root.name


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("config", "recipe", "catalog", "receipt", "manifest", "output"):
        parser.add_argument("--" + field, type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mount-for")
    mode.add_argument("--promote-revision")
    product = parser.add_mutually_exclusive_group()
    product.add_argument("--publicedge-decision-host")
    product.add_argument("--packet-notifications", action="store_true",
                        help="use customers/packet-observation/values.yaml as manifest")
    product.add_argument("--atlantic-session", action="store_true",
                        help="use reviewed Atlantic resources.yaml as manifest in Atlantic custody")
    args = parser.parse_args()
    transition = prepare
    if args.publicedge_decision_host is not None:
        from prepare_publicedge_api import installation_transition
        transition = installation_transition(args.publicedge_decision_host)
    if args.packet_notifications:
        transition = prepare_notifications
    if args.atlantic_session:
        from atlantic_session_repair import prepare_session
        transition = prepare_session
    inputs = (json.loads(args.config.read_bytes()), json.loads(args.recipe.read_bytes()),
              args.catalog.read_bytes(), json.loads(args.receipt.read_bytes()), args.manifest.read_bytes())
    if args.promote_revision is not None:
        phase, files = promote(*inputs, args.promote_revision, transition)
    else:
        phase, files = stage(*inputs, transition)
        if args.mount_for is not None:
            files = mount_revision(files, args.mount_for)
    print(json.dumps(dict(phase=phase, revision=publish(args.output, files),
                          commitments={k: digest(v) for k, v in files.items()})))
