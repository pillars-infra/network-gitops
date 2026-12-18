from pathlib import Path
import runpy
import subprocess


def test_self_checks_disclose_only_decisions():
    module = Path(__file__).resolve().parents[1] / "operations/releases/atlantic_fabric_authority.py"
    calls = []

    def runner(cmd, **kwargs):
        assert cmd[:4] == ["kubectl", "--request-timeout=5s", "auth", "can-i"]
        assert cmd[-2:] == ["--namespace", "kube-system"]
        assert "secret" not in " ".join(cmd)
        calls.append(cmd)
        if len(calls) == 1:
            return subprocess.CompletedProcess(cmd, 0, "yes\n")
        if len(calls) == 2:
            raise subprocess.TimeoutExpired(cmd, 8)
        if len(calls) == 3:
            return subprocess.CompletedProcess(cmd, 1, "", "private message")
        return subprocess.CompletedProcess(cmd, 1, "no\n")

    facts = runpy.run_path(str(module))["fabric_authority"](runner)
    assert len(calls) == len(facts) == 9
    assert facts["recordRead"] is True
    assert facts["ciliumRead"] is facts["ciliumConfigRead"] is None
    assert all(value is False for value in list(facts.values())[3:])
