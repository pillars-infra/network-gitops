"""Prepare one customer-owned artifact revision offline, preserving mount paths."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile

from prepare_publicedge_upgrade import prepare, require


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode()


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def stage(config, recipe, catalog_bytes, receipt, manifest):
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
    phase, candidate = prepare(recipe, target, manifest)
    updated = encode(candidate)
    new_sha = digest(updated)
    new_catalog = encode(dict(catalog, recipeSha256=new_sha))
    new_customer = dict(customer, recipeSha256=new_sha, catalogSha256=digest(new_catalog))
    return phase, {"recipe.json": updated, "baseline-recipe.json": baseline,
                   "catalog.json": new_catalog, "config.json": encode(dict(config, customer=new_customer))}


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
    args = parser.parse_args()
    phase, files = stage(json.loads(args.config.read_bytes()), json.loads(args.recipe.read_bytes()),
                         args.catalog.read_bytes(), json.loads(args.receipt.read_bytes()),
                         args.manifest.read_bytes())
    print(json.dumps(dict(phase=phase, revision=publish(args.output, files),
                          commitments={k: digest(v) for k, v in files.items()})))
