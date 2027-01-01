"""Offline acceptance for a product field transfer. Never prints snapshot values."""
import json
import sys

FIELDS = {
    ("v1", "ConfigMap"): [("data", "runtime.json")],
    ("v1", "Service"): [("metadata", "labels", "peering.re8ch.com/advertise"),
                        ("metadata", "annotations", "peering.re8ch.com/ttl-seconds")],
    ("peering.re8ch.com/v1alpha1", "Peer"): [("spec", "suspended")],
    ("peering.re8ch.com/v1alpha1", "PeerPolicy"): [("spec", "maxAdvertisements")],
    ("networking.advfab.org/v1alpha1", "AdvancedFabric"): [("spec", "componentAPI", "validitySeconds")],
    ("networking.advfab.org/v1alpha1", "TrafficPolicy"): [("spec", "profile")],
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def owners(doc, path):
    result = set()
    for entry in doc["metadata"]["managedFields"]:
        if entry.get("subresource"):
            continue
        fields = entry["fieldsV1"]
        for part in path:
            if "f:" + part not in fields:
                break
            fields = fields["f:" + part]
        else:
            require(entry["apiVersion"] == doc["apiVersion"], "version drift")
            result.add(entry["manager"])
    return result


def verify(bundle):
    manager = bundle["productManager"]
    old = bundle["previousManager"]
    require(manager and old and manager != old, "invalid managers")
    stages = ("before", "shared", "released", "upgraded", "rollback")
    identity = None
    versions = set()
    baseline = None
    for stage in stages:
        snap = bundle[stage]
        doc = snap["object"]
        meta = doc["metadata"]
        key = (doc["apiVersion"], doc["kind"])
        current = (snap["clusterUID"], *key, meta["name"], meta["uid"], meta.get("namespace"))
        require(all(current[:-1]), "missing identity")
        if identity is None:
            identity = current
        require(identity == current, "target changed")
        rv = meta["resourceVersion"]
        require(rv, "missing revision")
        if stage in stages[:3]:
            require(rv not in versions, "reused transfer revision")
            versions.add(rv)
        expected = {old} if stage == "before" else {old, manager} if stage == "shared" else {manager}
        values = {}
        for path in FIELDS[key]:
            value = doc
            for part in path:
                if part not in value:
                    break
                value = value[part]
            else:
                require(owners(doc, path) == expected, "unexpected field ownership")
                if path == ("data", "runtime.json"):
                    value = json.loads(value)
                    require(isinstance(value, dict), "invalid runtime")
                values[path] = json.dumps(value, sort_keys=True, allow_nan=False)
        require(values, "no product fields")
        if baseline is None:
            baseline = values
        require(baseline == values, "configuration changed")
    return {"checkedFields": len(baseline), "snapshotComparison": "passed", "runtime": "not_probed"}


if __name__ == "__main__":
    try:
        print(json.dumps(verify(json.load(sys.stdin))))
    except (ValueError, TypeError, KeyError, AttributeError):
        sys.exit("handoff evidence incomplete or inconsistent")
