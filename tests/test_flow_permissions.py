import runpy
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "customers/flow_permissions.py"


def exercise(monkeypatch, replies):
    calls = []

    def run(argv, **options):
        assert options["capture_output"] and options["timeout"] > 0
        assert argv[:3] == ["kubectl", "auth", "can-i"]
        calls.append(" ".join(argv[3:]))
        rc, stdout = next(replies)
        return subprocess.CompletedProcess(argv, rc, stdout, b"private diagnostic")

    monkeypatch.setattr(subprocess, "run", run)
    runpy.run_path(str(SCRIPT), run_name="__main__")
    return calls


def test_exact_flow_grant(monkeypatch):
    assert exercise(monkeypatch, iter([(0, b"yes\n")] + [(1, b"no\n")] * 7)) == [
        "get configmap/pillars-network-flows -n kube-system",
        "get secrets -A", "list pods -A", "list configmaps -n kube-system",
        "get configmap/unrelated-report-probe -n kube-system",
        "patch configmap/pillars-network-flows -n kube-system",
        "get services --subresource=proxy -A", "impersonate users",
    ]


@pytest.mark.parametrize("replies,reason", [
    ([(1, b"no")], "flow-read: required permission denied"),
    ([(0, b"yes"), (0, b"yes")], "secret-read: unexpected permission granted"),
    ([(0, b"yes"), (1, b"private detail")], "secret-read: authorization check inconclusive"),
    ([(0, b"yes"), (0, b"no")], "secret-read: authorization check inconclusive"),
])
def test_fail_closed(monkeypatch, replies, reason):
    with pytest.raises(SystemExit) as error:
        exercise(monkeypatch, iter(replies))
    assert str(error.value) == reason
