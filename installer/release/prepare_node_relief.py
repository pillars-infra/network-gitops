"""Prepare a customer recipe that eases load on, or because of, one node.

Two independent changes, both limited to existing scalar values because the
installer accepts nothing else:

* a Deployment pinned with nodeName stops being evicted while its node is
  unreachable. One of its key-only NoSchedule tolerations, which have no effect
  on a Pod that bypasses the scheduler, becomes a NoExecute toleration.
* a DaemonSet leaves one node. That node's entry in the hostname list is
  replaced by another entry of the same list, which keeps the array shape.

The first run returns the policy-only amendment. Run it again on the committed
result to get the values. This only prepares input and never contacts a cluster.
"""
import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path

UNREACHABLE = "node.kubernetes.io/unreachable"
POD = "/spec/template/spec"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def select(recipe, kind, target):
    namespace, name = target.split("/")
    path = f"/apis/apps/v1/namespaces/{namespace}/{kind.lower()}s/{name}"
    found = [r for r in recipe["resources"] if r["path"] == path]
    require(len(found) == 1, f"{kind} is not in the recipe exactly once")
    item, = found
    require(item["ownership"] == "infra-managed" and item["retain"] is False
            and item["document"]["kind"] == kind, "unexpected owner or kind")
    return item, item["document"]["spec"]["template"]["spec"]


def tolerate_unreachable(recipe, target):
    item, pod = select(recipe, "Deployment", target)
    require(pod.get("nodeName"), "Deployment is not pinned with nodeName")
    tolerations = pod.get("tolerations", [])
    require(not any(t.get("effect") in (None, "", "NoExecute") and t.get("operator") == "Exists"
                    and t.get("key") in (None, "", UNREACHABLE) and "tolerationSeconds" not in t
                    for t in tolerations), "Deployment already tolerates an unreachable node")
    # An entry with a value cannot be reused: Exists forbids one, and it cannot be removed.
    usable = [i for i, t in enumerate(tolerations)
              if set(t) == {"key", "operator", "effect"} and t["operator"] == "Exists"
              and t["effect"] == "NoSchedule"]
    require(usable, "no key-only NoSchedule toleration to reuse")
    base = f"{POD}/tolerations/{usable[0]}"
    return item, {f"{base}/effect": "NoExecute", f"{base}/key": UNREACHABLE}


def leave_node(recipe, target, node):
    item, pod = select(recipe, "DaemonSet", target)
    required = "requiredDuringSchedulingIgnoredDuringExecution"
    terms = pod["affinity"]["nodeAffinity"][required]["nodeSelectorTerms"]
    require(len(terms) == 1 and set(terms[0]) == {"matchExpressions"}
            and len(terms[0]["matchExpressions"]) == 1, "unexpected node affinity")
    expression = terms[0]["matchExpressions"][0]
    require(expression["key"] == "kubernetes.io/hostname" and expression["operator"] == "In",
            "node affinity is not a hostname list")
    values = expression["values"]
    require(values.count(node) == 1, "node is not listed exactly once")
    others = [v for v in values if v != node]
    require(others, "DaemonSet would have no node left")
    pointer = f"{POD}/affinity/nodeAffinity/{required}/nodeSelectorTerms/0/matchExpressions/0/values/{values.index(node)}"
    return item, {pointer: others[0]}


def replace(document, pointer, value):
    *parents, last = pointer.strip("/").split("/")
    for part in parents:
        document = document[int(part) if isinstance(document, list) else part]
    last = int(last) if isinstance(document, list) else last
    before, document[last] = document[last], value
    return before


def prepare(recipe, target_uid, deployment=None, daemonset=None, node=None):
    require(target_uid and recipe["targetUID"] == target_uid and recipe["schemaVersion"] == 1
            and recipe["kind"] == "CustomerNetworkRecipe"
            and recipe["fieldManager"] == "pillars-installer", "wrong customer baseline")
    require(bool(daemonset) == bool(node), "a DaemonSet and a node are needed together")
    candidate = deepcopy(recipe)
    edits = []
    if deployment:
        edits.append(tolerate_unreachable(candidate, deployment))
    if daemonset:
        edits.append(leave_node(candidate, daemonset, node))
    require(edits, "nothing selected")
    missing = [(item, p) for item, change in edits for p in change if p not in item["upgradePointers"]]
    if missing:
        for item, pointer in missing:
            item["upgradePointers"].append(pointer)
        return "policy-only", candidate, [{"id": i["id"], "pointer": p} for i, p in missing], None
    changes = [{"id": item["id"], "pointer": p, "from": replace(item["document"], p, v), "to": v}
               for item, change in edits for p, v in change.items()]
    return "values-only", candidate, changes, [item["id"] for item, _ in edits]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("output", type=Path, nargs="?", help="omit to preview without writing")
    parser.add_argument("--target-uid", required=True)
    parser.add_argument("--pinned-deployment", metavar="NAMESPACE/NAME")
    parser.add_argument("--daemonset", metavar="NAMESPACE/NAME")
    parser.add_argument("--leave-node")
    args = parser.parse_args()
    phase, candidate, changes, write_ids = prepare(
        json.loads(args.baseline.read_bytes()), args.target_uid,
        args.pinned_deployment, args.daemonset, args.leave_node)
    data = encode(candidate)
    if args.output:
        with os.fdopen(os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
            f.write(data)
    print(json.dumps({"phase": phase, "changes": changes, "writeIds": write_ids,
                      "recipeSha256": "sha256:" + hashlib.sha256(data).hexdigest()}, indent=1))
