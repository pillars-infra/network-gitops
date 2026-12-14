"""One deterministic successor for each verified customer receipt."""
import copy
import hashlib
import json
import re
from prepare_publicedge_upgrade import require

MANIFEST = "2dbdfa097b699f1f861303e9ce2a31775482aefc0c4053fe0b092a7941baf8a9"
REPO = "ghcr.io/pillars-infra/public-edge-manager-api@sha256:"
BASE = REPO + "2a424c229649d74beb5841a32cc674b80e6623b6cc624f3916adcd9b57ed53f5"
NAME = "pillars-network-publicedge-api"
POINTER = "/spec/template/spec/containers/0/image"


def installation_transition(host):
    require("." in host and len(host) <= 253 and all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
        for part in host.split(".")), "invalid decision hostname")
    endpoint = "https://" + host + "/internal/v1/installation/decision"

    def prepare(recipe, target, manifest):
        require(hashlib.sha256(manifest).hexdigest() == MANIFEST, "unreviewed API release")
        image = json.loads(manifest)["images"]["api"]
        require(re.fullmatch(re.escape(REPO) + "[0-9a-f]{64}", image), "untrusted API image")
        require(target and recipe["targetUID"] == target and recipe["fieldManager"] == "pillars-installer"
                and recipe["kind"] == "CustomerNetworkRecipe" and recipe["schemaVersion"] == 1,
                "customer identity mismatch")
        candidate = copy.deepcopy(recipe)
        item, = [x for x in candidate["resources"] if x["document"]["kind"] == "Deployment"
                 and x["document"]["metadata"]["name"] == NAME]
        doc = item["document"]
        ns = doc["metadata"]["namespace"]
        require(item["expectedUID"] and item["ownership"] == "infra-managed" and not item["retain"]
                and doc["apiVersion"] == "apps/v1"
                and item["path"] == f"/apis/apps/v1/namespaces/{ns}/deployments/{NAME}",
                "customer does not own API")
        api = doc["spec"]["template"]["spec"]["containers"][0]
        require(api["name"] == "api" and api["image"] in (BASE, image), "unexpected baseline")
        binding = [{"name": "PUBLICEDGE_INSTALLATION_DECISION_URL", "value": endpoint}]
        require("env" not in api or api["env"] == binding, "existing settings conflict")
        if api["image"] != image:
            if POINTER not in item["upgradePointers"]:
                item["upgradePointers"].append(POINTER)
                return "policy-only", candidate
            api["image"] = image
            return "api-image", candidate
        require("env" not in api, "already registered")
        api["env"] = binding
        return "installation-verifier", candidate
    return prepare
