from pathlib import Path
import subprocess

import yaml


def render(directory):
    result = subprocess.check_output(["kubectl", "kustomize", str(directory)], text=True)
    return {(obj["kind"], obj["metadata"]["name"]): obj for obj in yaml.safe_load_all(result)}


def test_reader_is_exact_subset_of_each_customer():
    root = Path(__file__).resolve().parents[1] / "customers/access/overlays"
    name = "pillars-network-flows-reader"
    for customer in ("atlantic", "re8ch"):
        overlay = root / customer
        full = render(overlay)
        reader = render(overlay / "flow-reader")
        assert set(reader) == {("Role", name), ("RoleBinding", name)}
        for key, obj in reader.items():
            assert obj == full[key]
            assert obj["metadata"]["namespace"] == "kube-system"
        assert reader["Role", name]["rules"] == [{
            "apiGroups": [""], "resources": ["configmaps"],
            "resourceNames": ["pillars-network-flows"], "verbs": ["get"],
        }]
        binding = reader["RoleBinding", name]
        assert binding["roleRef"] == {
            "apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": name,
        }
        assert binding["subjects"] == full["RoleBinding", "pillars-runtime-report-reader"]["subjects"]
        assert len(binding["subjects"]) == 1
