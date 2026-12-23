"""Bind installer inputs to reviewed, byte-preserved supplier release manifests."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

import prepare_clis

ROOT = Path(__file__).resolve().parent
PRODUCTS = {
    "public-edge-manager": {"publicedge-api": "api", "publicedge-runtime": "runtime"},
    "advanced-fabrics-core": {"fabric-api": "api", "fabric-runtime": None},
    "among-clusters": {"among-api": "api", "among-agent": "runtime",
                       "among-hub": "runtime", "among-gateway": "runtime"},
    # Released on its own schedule, with the programs for outside computers.
    "among-clusters/edge-node": {"edge-node": "relay"},
}
SEPARATE = {"among-clusters/edge-node": ("node-v", "edge-node.yaml")}


def line_of(repo, tag):
    """A repository can have more than one release line; the tag tells which."""
    return next((line for line, (prefix, _) in SEPARATE.items()
                 if line.startswith(repo + "/") and tag.startswith(prefix)), repo)


def signer(line):
    return SEPARATE.get(line, ("", "infra-api-delivery.yaml"))[1]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_manifest(src, repo, pin, verified):
    tag, commit = pin["release"], pin["sourceCommit"]
    prefix = SEPARATE.get(repo, ("api-v",))[0]
    require(repo in PRODUCTS and re.fullmatch(prefix + r"[0-9][a-zA-Z0-9.-]*", tag)
            and re.fullmatch(r"[0-9a-f]{40}", commit), "invalid supplier release")
    path = src / "manifests" / f"{repo.split('/')[0]}-{tag}.json"
    raw = path.read_bytes()
    require(not path.is_symlink() and hashlib.sha256(raw).hexdigest() == pin["manifestSHA256"],
            f"{repo} manifest digest mismatch")
    doc = json.loads(raw)
    require(doc["schemaVersion"] == 1 and doc["release"] == tag and doc["sourceCommit"] == commit,
            f"{repo} release or commit mismatch")
    verified[path] = (repo, commit)
    return doc


def verify_locks(src, template, components, cli):
    verified, pins = {}, {}
    sources = template["componentSources"]
    require(template["schemaVersion"] == 1 and len(sources) == len(PRODUCTS),
            "one source for each release line required")
    for source in sources:
        url, tag = source["repository"], source["release"]
        name = url.rsplit("/", 1)[-1]
        repo = line_of(name, tag)
        require(url == f"https://github.com/pillars-infra/{name}" and repo in PRODUCTS
                and repo not in pins, "unexpected or duplicate supplier")
        require(source["manifestURL"] == f"{url}/releases/download/{tag}/delivery-manifest.json",
                "wrong supplier manifest URL")
        manifest = read_manifest(src, repo, source, verified)
        require(manifest["images"] == source["images"], f"{repo} image lock mismatch")
        pins[repo] = manifest

    expected = {}
    for repo, roles in PRODUCTS.items():
        for component, role in roles.items():
            selected = [c for c in components if c["componentId"] == component]
            require(len(selected) == 1 and selected[0].get("bundleUrl", "").endswith(
                f"/{component}.bundle.json"), f"missing or misbound {component}")
            require(selected[0]["source"]["sourceCommit"] == pins[repo]["sourceCommit"],
                    f"{component} chart revision mismatch")
            # AdvFab runtime renders external dataplane images, not a supplier runtime OCI.
            expected[component] = pins[repo]["images"][role] if role else None

    for tool in prepare_clis.checked(cli)["tools"]:
        repo = tool["repository"].split("/")[-1]
        files = read_manifest(src, repo, tool, verified)["files"]
        for item in tool["platforms"].values():
            require(files[item["asset"]] == "sha256:" + item["sha256"], "CLI asset mismatch")
        require(files["LICENSE"] == "sha256:" + tool["licenseSHA256"], "CLI license mismatch")
    return expected, verified


def verify_images(component, images, expected):
    pin = expected.get(component)
    # The HTTPS proxy beside the relay is a pinned upstream image, not a product image.
    if component == "edge-node":
        images = {image for image in images if not re.match(r"docker\.io/library/nginx@", image)}
    if pin:
        require(images == {pin}, f"{component} image does not match supplier manifest")
    else:
        require(not any(image.startswith("ghcr.io/pillars-infra/") for image in images),
                "unmapped supplier image")


if __name__ == "__main__":
    # Verify each unique upstream attestation when reviewing new lock material.
    src = ROOT / "catalog-source"
    _, manifests = verify_locks(src, json.loads((src / "source-lock.json").read_text()),
                                json.loads((src / "lock.json").read_text())["components"],
                                json.loads((ROOT / "cli-lock.json").read_text()))
    for path, (line, commit) in manifests.items():
        owner = f"pillars-infra/{line.split('/')[0]}"
        subprocess.run(["gh", "attestation", "verify", str(path), "-R", owner,
                        "--signer-workflow", f"{owner}/.github/workflows/{signer(line)}",
                        "--source-digest", commit], check=True)
