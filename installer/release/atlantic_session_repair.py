"""Prepare a bounded session change in Atlantic customer custody only."""
from copy import deepcopy
from hashlib import sha256
import json

from prepare_publicedge_upgrade import require

REFERENCE = "06e2fb7b3ce2f468015928d19e884fecaac2555f4398ccfbec0f05857c226171"
NAME = "among-clusters-gateway"
NS = "among-clusters"


def session_field(doc):
    containers = doc["spec"]["template"]["spec"]["containers"]
    i, = [i for i, c in enumerate(containers) if c["name"] == "gateway"]
    env = containers[i]["env"]
    j, = [j for j, e in enumerate(env) if e["name"] == "PEER_SESSIONS_JSON"]
    return env[j], f"/spec/template/spec/containers/{i}/env/{j}/value"


def prepare_session(recipe, target, manifest):
    import yaml
    require(sha256(manifest).hexdigest() == REFERENCE, "unreviewed Atlantic reference")
    require(target and recipe["targetUID"] == target and recipe["kind"] == "CustomerNetworkRecipe"
            and recipe["schemaVersion"] == 1 and recipe["fieldManager"] == "pillars-installer",
            "wrong customer baseline")
    reference = {d["kind"]: d for d in yaml.safe_load_all(manifest) if d and
                 d["metadata"].get("namespace") == NS and d["metadata"]["name"] == NAME}
    candidate = deepcopy(recipe)
    def item(kind, plural):
        group = reference[kind]["apiVersion"]
        path = f"/apis/{group}/namespaces/{NS}/{plural}/{NAME}"
        entry, = [r for r in candidate["resources"] if r["path"] == path]
        doc = entry["document"]
        require(doc["metadata"]["name"] == NAME and doc["metadata"]["namespace"] == NS
                and doc["kind"] == kind and doc["apiVersion"] == group
                and entry["ownership"] == "infra-managed" and entry["expectedUID"]
                and entry["retain"] is False, "wrong object identity or ownership")
        return entry
    policy = item("NetworkPolicy", "networkpolicies")
    require(policy["document"]["spec"] == reference["NetworkPolicy"]["spec"], "egress policy drift")
    entry = item("Deployment", "deployments")
    current, pointer = session_field(entry["document"])
    approved, _ = session_field(reference["Deployment"])
    actual, = json.loads(current["value"])
    expected, = json.loads(approved["value"])
    require(actual.keys() == expected.keys() and actual["expectedSPIFFEID"] == expected["expectedSPIFFEID"]
            and len(actual["endpoints"]) == len(set(actual["endpoints"])) == 3
            and actual["endpoints"][2] == expected["endpoints"][2]
            and set(actual["endpoints"][:2]).isdisjoint(expected["endpoints"]),
            "session state differs from the diagnosed shape")
    if pointer not in entry["upgradePointers"]:
        entry["upgradePointers"].append(pointer)
        return "policy-only", candidate
    current["value"] = approved["value"]
    return "session-only", candidate
