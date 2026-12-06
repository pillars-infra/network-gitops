"""Validate explicit, protected legacy writer state transitions."""
import os


def validate(values):
    action = values.get("STATE_ACTION") or "reconcile"
    if action not in {"reconcile", "suspend", "resume"}:
        raise ValueError("unknown writer state action")
    if action == "reconcile":
        return
    if (values.get("MODE") != "reconcile" or values.get("EXECUTE") != "true"
            or any(values.get(key) == "true" for key in ("DRY_RUN", "FORCE", "RESET"))
            or values.get("FORCE_OBJECT")):
        raise ValueError("writer control requires execute of accepted state, without dry-run, force or reset")


if __name__ == "__main__":
    validate(os.environ)
