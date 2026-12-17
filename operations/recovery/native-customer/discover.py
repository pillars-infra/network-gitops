"""Locate the active customer recipe without executing any unit command."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

UNIT = "pillars-network-reconcile"


def show(unit, prop):
    return subprocess.check_output(
        ["systemctl", "show", UNIT + unit, "--property=" + prop, "--value"],
        text=True,
        timeout=10,
        stderr=subprocess.DEVNULL,
    ).strip()


def absolute(value):
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("absolute path required")
    return path


def locate(command):
    matches = re.findall(r"argv\[\]=([^;]+) ;", command)
    if len(matches) != 1 or any(c in matches[0] for c in "\\'\"$%"):
        raise ValueError("expected one literal installer command")
    args = matches[0].split()
    installer = absolute(args[0])
    if installer.name != "pillars-installer" or args[1] != "install":
        raise ValueError("unexpected installer")

    def value(flag):
        if args.count(flag) != 1:
            raise ValueError("missing or duplicate option")
        return args[args.index(flag) + 1]

    return (
        installer,
        absolute(value("--config")),
        absolute(value("--receipt")),
        value("--expect-digest"),
    )


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def discover(command, record=None, paths=False):
    installer, config_path, receipt_path, expected = locate(command)
    config = json.loads(config_path.read_bytes())
    customer = config["customer"]
    recipe_path = absolute(customer["recipeFile"])
    catalog_path = absolute(customer["catalogFile"])
    recipe = json.loads(recipe_path.read_bytes())
    raw = catalog_path.read_bytes()
    catalog = json.loads(raw)
    job = json.loads(receipt_path.read_bytes())
    receipt = job["receipt"]
    sha = digest(
        json.dumps(
            recipe,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    )
    target = customer["targetUID"]
    uid = customer["record"]["uid"]
    if not target or not uid or not expected:
        raise ValueError("missing identity")
    checks = {
        "customer": config["profile"]
        == catalog["profile"]
        == receipt["profile"]
        == "customer"
        and recipe["kind"] == "CustomerNetworkRecipe",
        "target": target == recipe["targetUID"] == receipt["targetUID"],
        "record": uid == receipt["recordUID"],
        "recipe": sha
        == catalog["recipeSha256"]
        == customer["recipeSha256"]
        == receipt["recipeSha256"],
        "catalog": digest(raw) == customer["catalogSha256"],
        "plan": expected == receipt["planDigest"],
        "applied": job["status"] == "applied" and job["completed"] == job["total"] > 0,
    }
    if record is not None:
        meta = record["metadata"]
        live = json.loads(record["data"]["installation.json"])
        checks["liveRecord"] = (
            record["kind"] == "ConfigMap"
            and meta["name"] == "pillars-network-installation"
            and meta["namespace"] == "kube-system"
            and meta["uid"] == uid
            and live["mode"] == "customer"
            and live["state"] == "ready"
            and live["targetUID"] == target
            and live["recipeSha256"] == sha
            and live["catalogSha256"] == digest(raw)
        )
    result = {
        "checks": checks,
        "liveRecordChecked": record is not None,
        "timerActive": show(".timer", "ActiveState") == "active",
    }
    if paths:
        result["localPaths"] = dict(
            installer=str(installer),
            config=str(config_path),
            recipe=str(recipe_path),
            catalog=str(catalog_path),
            receipt=str(receipt_path),
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-paths", action="store_true")
    parser.add_argument("--record-stdin", action="store_true")
    args = parser.parse_args()
    try:
        result = discover(
            show(".service", "ExecStart"),
            json.load(sys.stdin) if args.record_stdin else None,
            args.local_paths,
        )
    except (
        OSError,
        subprocess.SubprocessError,
        LookupError,
        ValueError,
        TypeError,
        AttributeError,
    ):
        sys.exit("Cannot verify native unit, private artifacts or receipt")
    print(json.dumps(result))
    sys.exit(0 if result["timerActive"] and all(result["checks"].values()) else 1)
