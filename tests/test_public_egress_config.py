import importlib.util
from pathlib import Path

import pytest

path = Path(__file__).resolve().parents[1] / "operations/releases/public_egress_config.py"
spec = importlib.util.spec_from_file_location("public_egress_config", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_tls_and_auth_are_required_on_both_ends():
    server, provider = module.configs("egress.example.com", "x" * 48)
    listener = server["listeners"][0]
    client = provider["proxies"][0]
    assert listener["users"][0]["password"] == client["password"]
    assert listener["certificate"] and listener["private-key"]
    assert "mixed-port" not in server
    assert client["skip-cert-verify"] is False
    assert client["sni"] == client["server"]


def test_rejects_missing_auth_and_non_hostname():
    with pytest.raises(ValueError):
        module.configs("egress.example.com", "")
    with pytest.raises(ValueError):
        module.configs("http://egress.example.com", "x" * 48)
