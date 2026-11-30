import importlib.util
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "operations/releases/atlantic_autonomy.py"
spec = importlib.util.spec_from_file_location("atlantic_autonomy", MODULE)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_empty_offline_gateway_has_no_business_routes():
    assert module.violations("kind: Deployment\nmetadata: {name: among-clusters-gateway}\nspec:\n  template:\n    spec:\n      containers: [{name: gateway, env: []}]\n") == []


def test_current_routes_are_reported_before_migration():
    root = MODULE.parents[2]
    findings = module.violations((root / "releases/networking-native-atlantic-among-clusters/resources.yaml").read_text())
    assert any(item.get("requiredReplacement") == "cluster-specific API" for item in findings)
    assert any(item["direction"] == "EXPORTS_FILE" for item in findings)
