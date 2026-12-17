"""Check the reporting identity without logging cluster responses."""
import subprocess

CHECKS = (
    ("flow-read", True, "get configmap/pillars-network-flows -n kube-system"),
    ("secret-read", False, "get secrets -A"),
    ("pod-list", False, "list pods -A"),
    ("configmap-list", False, "list configmaps -n kube-system"),
    ("unrelated-read", False, "get configmap/unrelated-report-probe -n kube-system"),
    ("flow-write", False, "patch configmap/pillars-network-flows -n kube-system"),
    ("service-proxy", False, "get services --subresource=proxy -A"),
    ("impersonation", False, "impersonate users"),
)


def verify():
    for label, required, request in CHECKS:
        try:
            result = subprocess.run(
                ["kubectl", "auth", "can-i", *request.split()],
                capture_output=True, timeout=20, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise SystemExit(f"{label}: authorization check unavailable") from None
        # kubectl exits 1 for an explicit denial as well as for transport errors.
        outcome = (result.returncode, result.stdout.strip())
        if outcome not in ((0, b"yes"), (1, b"no")):
            raise SystemExit(f"{label}: authorization check inconclusive")
        if required != (outcome == (0, b"yes")):
            reason = "required permission denied" if required else "unexpected permission granted"
            raise SystemExit(f"{label}: {reason}")


if __name__ == "__main__":
    verify()
