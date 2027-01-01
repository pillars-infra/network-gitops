"""Offline #648 evidence only. No authority, transport or runtime acceptance.

The caller supplies the expected existing identity, PublicEdge route and session
independently of the observations. Share one receipt set across synthetic attempts.
Identifiers are bounded opaque references, never credentials.
The stage results are preserved separately even if the overall verdict is denied.
"""

FIELDS = {"subject", "targetUid", "targetRevision", "domain", "route", "session",
          "method", "requestId"}
RESULTS = {
    "rbac": ("allowed", "denied", "unknown"),
    "consumer_rpc": ("ok", "denied", "transport_failed", "unknown"),
}


def identifier(value):
    return type(value) is str and value.isprintable() and value.strip() == value and 0 < len(value) <= 256 and not any(ch.isspace() for ch in value)


def reduce_path(expected, observations, used_receipts):
    """Consume a valid batch once. Invalid evidence raises without consuming IDs."""
    if (type(expected) is not dict or expected.keys() != FIELDS
            or not all(map(identifier, expected.values()))):
        raise ValueError("invalid expected consumer path")

    results = {}
    pending = set()
    for item in observations:
        if type(item) is not dict or item.keys() != {"path", "stage", "receipt", "result"}:
            raise ValueError("invalid observation")
        if item["path"] != expected:
            raise ValueError("consumer path mismatch")
        stage, receipt, result = item["stage"], item["receipt"], item["result"]
        if not identifier(stage) or stage not in RESULTS or stage in results:
            raise ValueError("invalid or duplicate stage")
        if not identifier(receipt) or receipt in pending or receipt in used_receipts:
            raise ValueError("invalid or reused receipt")
        if result not in RESULTS[stage]:
            raise ValueError("invalid stage result")
        results[stage] = result
        pending.add(receipt)

    rbac = results.get("rbac", "unknown")
    rpc = results.get("consumer_rpc", "unknown")
    if rbac == "denied" and rpc == "ok":
        raise ValueError("contradictory consumer evidence")
    used_receipts.update(pending)
    if "denied" in (rbac, rpc):
        verdict = "denied"
    elif rpc == "transport_failed":
        verdict = "transport_failed"
    elif rbac == "allowed" and rpc == "ok":
        verdict = "success"
    else:
        verdict = "unknown"
    return {"verdict": verdict, "rbac": rbac, "consumer_rpc": rpc}
