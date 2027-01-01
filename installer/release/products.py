#!/usr/bin/env python3
"""Everything this installer knows about the products it installs: which release of each, and its digest.

products.json is the only list of versions. Each product builds, tests, signs and publishes its own files;
this program downloads them without credentials, checks them and writes what the installer reads.

  products.py resolve OUTPUT --release TAG --task-image IMAGE   write the catalog and the list of CLIs
  products.py attest                                            check who built every listed release
  products.py update                                            move products.json to the newest releases
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
import urllib.error
import urllib.request

HERE = Path(__file__).resolve().parent
OWNER = "https://github.com/pillars-infra"
API = "infra-api-delivery.yaml"
# A repository may release separate lines; the start of the tag tells which.
LINES = {
    "public-edge-manager": {"tags": "api-v", "workflow": API, "cli": "edgectl"},
    "advanced-fabrics-core": {"tags": "api-v", "workflow": API, "cli": "fabricctl"},
    "among-clusters": {"tags": "api-v", "workflow": API, "cli": "among"},
    "among-clusters/edge-node": {"tags": "node-v", "workflow": "edge-node.yaml"},
}
PINNED = re.compile(r"[^\s@]+@sha256:[0-9a-f]{64}")
HEX = re.compile(r"[0-9a-f]{64}")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def fetch(url, limit=8 * 1024 * 1024):
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                raw = response.read(limit + 1)
            require(len(raw) <= limit, f"{url} is too large")
            return raw
        except (urllib.error.URLError, TimeoutError) as error:
            if attempt == 3 or isinstance(error, urllib.error.HTTPError) and error.code < 500:
                raise
            time.sleep(2 ** attempt)


def repository(line):
    return f"{OWNER}/{line.split('/')[0]}"


def asset(line, pin, name):
    return f"{repository(line)}/releases/download/{pin['release']}/{name}"


def manifests(products, fetch=fetch):
    """The manifest of every listed release, which names the digest of each of its files."""
    require(products.get("schemaVersion") == 1 and set(products["products"]) == set(LINES),
            "products.json must list every product once")
    result = {}
    for line, pin in products["products"].items():
        require(set(pin) == {"release", "sourceCommit", "manifestSHA256"}
                and re.fullmatch(LINES[line]["tags"] + r"[0-9][0-9A-Za-z.-]*", pin["release"])
                and re.fullmatch(r"[0-9a-f]{40}", pin["sourceCommit"]) and HEX.fullmatch(pin["manifestSHA256"]),
                f"{line}: a fixed release, commit and digest are required")
        raw = fetch(asset(line, pin, "delivery-manifest.json"))
        require(sha(raw) == pin["manifestSHA256"], f"{line}: the manifest differs from products.json")
        manifest = json.loads(raw)
        require((manifest["schemaVersion"], manifest["release"], manifest["sourceCommit"])
                == (1, pin["release"], pin["sourceCommit"]), f"{line}: the manifest is of another release")
        result[line] = manifest
    return result


def images_of(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "image":
                yield item
            else:
                yield from images_of(item)
    elif isinstance(value, list):
        for item in value:
            yield from images_of(item)


def check_bundle(raw, name, digest, allowed):
    """A component file must be the released one, and use only images that its own release lists."""
    require("sha256:" + sha(raw) == digest, f"{name}: the file differs from its release")
    bundle = json.loads(raw)
    require(bundle["schemaVersion"] == 1 and bundle["componentId"] == name, f"{name}: the file is of another component")
    for image in images_of(bundle["resources"]):
        require(isinstance(image, str) and PINNED.fullmatch(image), f"{name}: an image has no digest: {image}")
        require(image in allowed or not image.startswith("ghcr.io/pillars-infra/"),
                f"{name}: its release does not list {image}")
    return bundle


def settings_of(bundle):
    found = set()
    for binding in bundle["bindings"]:
        found |= set(re.findall(r"\$\{([^}]+)\}", binding.get("template", "${" + binding["input"] + "}")))
    return found


# The installer works these out itself; every other setting must be asked for in the profile.
OWN_SETTINGS = {"installation.namespace", "cluster.id", "cluster.nodes", "cluster.publicEdgeAffinity", "among.tenant",
                "among.trustDomain", "among.hubURL", "publicedge.nameserver"}


def lock(products, catalog, released, release, task_image, fetch=fetch):
    require(re.fullmatch(r"installer-v[0-9A-Za-z._-]+", release), "a fixed installer release is required")
    require(re.fullmatch(r"ghcr\.io/pillars-infra/pillars-task@sha256:[0-9a-f]{64}", task_image),
            "the task image must be the published one, by digest")
    components, asked = [], {}
    for component in catalog["components"]:
        name, entry = component["componentId"], {key: value for key, value in component.items() if key != "product"}
        if "product" in component:
            line = component["product"]
            pin, manifest, file = products["products"][line], released[line], f"{name}.bundle.json"
            require(file in manifest["files"], f"{line} {pin['release']} does not publish {file}")
            entry.update(bundleUrl=asset(line, pin, file), bundleSha256=manifest["files"][file],
                         source={"repository": repository(line), **pin})
        if "builtin" not in entry:
            allowed = released[component["product"]]["images"].values() if "product" in component else ()
            bundle = check_bundle(fetch(entry["bundleUrl"]), name, entry["bundleSha256"], allowed)
            asked[name] = settings_of(bundle)
        components.append(entry)
    for profile in catalog["profiles"]:
        offered = OWN_SETTINGS | set(profile["settingsSchema"]["properties"])
        for name in profile["componentIds"]:
            unknown = {setting for setting in asked.get(name, ()) if not setting.startswith("network.")} - offered
            require(not unknown, f"{name} asks for {sorted(unknown)}, which the {profile['profileId']} profile does not offer")
    return {"schemaVersion": 1, "releaseId": release, "localOnly": False, "taskImage": task_image,
            "profiles": catalog["profiles"], "components": components, "limitations": catalog["limitations"]}


def clis(products, released):
    """The three command-line programs, as their own releases publish them."""
    tools = []
    for line, about in LINES.items():
        if "cli" not in about:
            continue
        pin, files = products["products"][line], released[line]["files"]
        digest = lambda name: files[name].removeprefix("sha256:")
        tool = {"name": about["cli"], "repository": f"pillars-infra/{line}", **pin,
                "platforms": {arch: {"asset": f"{about['cli']}-linux-{arch}", "sha256": digest(f"{about['cli']}-linux-{arch}")}
                              for arch in ("amd64", "arm64")},
                "licenseSHA256": digest("LICENSE")}
        if line == "advanced-fabrics-core":
            chart = f"fabric-api-{pin['release'].removeprefix('api-v')}.tgz"
            tool["apiArtifact"] = {
                "kind": "helm-chart", "asset": chart, "url": asset(line, pin, chart), "sha256": digest(chart),
                "image": released[line]["images"]["api"], "requiredValues": {"access.readOnly": True},
                "consumer": "explicit customer recipe additions; existing AdvancedFabric guarded-apply configuration is preserved"}
        tools.append(tool)
    return {"schemaVersion": 1, "tools": tools}


def sources(products, released):
    return {"schemaVersion": 1, "componentSources": [
        {"repository": repository(line), **pin, "manifestURL": asset(line, pin, "delivery-manifest.json"),
         "images": released[line]["images"]} for line, pin in products["products"].items()]}


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def attest(products):
    for line, pin in products["products"].items():
        path = Path(f"{line.replace('/', '-')}-manifest.json")
        path.write_bytes(fetch(asset(line, pin, "delivery-manifest.json")))
        owner = f"pillars-infra/{line.split('/')[0]}"
        try:
            subprocess.run(["gh", "attestation", "verify", str(path), "-R", owner, "--signer-workflow",
                            f"{owner}/.github/workflows/{LINES[line]['workflow']}", "--source-digest", pin["sourceCommit"]],
                           check=True)
        finally:
            path.unlink()


def newest(line, listed):
    """The latest finished release of a line. The manifest is uploaded with it, so its absence means unfinished."""
    tags = LINES[line]["tags"]
    found = [release for release in listed if release["tag_name"].startswith(tags) and not release["draft"]
             and any(item["name"] == "delivery-manifest.json" for item in release["assets"])]
    return max(found, key=lambda release: release["published_at"])["tag_name"]


def update(products):
    """Moves each product to its newest release, and reports what moved."""
    moved = []
    for line, pin in products["products"].items():
        listed = json.loads(subprocess.check_output(
            ["gh", "api", f"repos/pillars-infra/{line.split('/')[0]}/releases?per_page=100"]))
        tag = newest(line, listed)
        if tag != pin["release"]:
            raw = fetch(asset(line, {"release": tag}, "delivery-manifest.json"))
            moved.append(f"{line}: {pin['release']} -> {tag}")
            pin.update(release=tag, sourceCommit=json.loads(raw)["sourceCommit"], manifestSHA256=sha(raw))
    return moved


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    resolve = commands.add_parser("resolve")
    resolve.add_argument("output", type=Path)
    resolve.add_argument("--release", required=True)
    resolve.add_argument("--task-image", required=True)
    commands.add_parser("attest")
    commands.add_parser("update")
    args = parser.parse_args()
    products = json.loads((HERE / "products.json").read_text())
    if args.command == "attest":
        attest(products)
    elif args.command == "update":
        moved = update(products)
        write(HERE / "products.json", products)
        print("\n".join(moved))
    else:
        released = manifests(products)
        catalog = json.loads((HERE / "catalog.json").read_text())
        result = lock(products, catalog, released, args.release, args.task_image)
        (args.output / "profiles").mkdir(parents=True)
        write(args.output / "profiles/lock.json", result)
        write(args.output / "component-cli-lock.json", clis(products, released))
        write(args.output / "catalog-source.json", sources(products, released))


if __name__ == "__main__":
    main()
