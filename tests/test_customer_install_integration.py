"""Opt-in acceptance on an explicitly selected disposable kind cluster."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = os.environ.get("NETWORK_CUSTOMER_TEST_KUBECONFIG")
CONTEXT = os.environ.get("NETWORK_CUSTOMER_TEST_CONTEXT", "")
pytestmark = pytest.mark.skipif(not CONFIG or not CONTEXT.startswith("kind-"), reason="requires an explicit disposable kind connection")


def test_customer_first_install_replay_update_and_rejections(tmp_path):
    def run(argv, success=True):
        result = subprocess.run(argv, text=True, capture_output=True, timeout=600)
        assert (result.returncode == 0) == success, result.stderr
        return result.stdout

    kube = ["kubectl", "--kubeconfig", CONFIG, "--context", CONTEXT]
    cli = [sys.executable, str(ROOT / "operations/releases/customer_install.py")]
    connection = ["--kubeconfig", CONFIG, "--context", CONTEXT]
    run(["helm", "package", str(ROOT / "tests/fixtures/customer-chart"), "--destination", str(tmp_path)])
    chart = next(tmp_path.glob("*.tgz"))
    config = tmp_path / "customer.yaml"
    plan = tmp_path / "plan.json"
    receipt = tmp_path / "receipt.json"
    spec = {"version": 1, "installation": "network-product-test", "namespace": "default",
            "chart": {"path": chart.name, "sha256": hashlib.sha256(chart.read_bytes()).hexdigest()},
            "values": {"response": "first-install", "bootstrap": True}}
    config.write_text(yaml.safe_dump(spec))

    def prepare():
        output = run(cli + ["prepare", *connection, "--config", str(config), "--plan", str(plan)])
        return json.loads(output)["planDigest"]

    def apply(digest, success=True, bootstrap=True):
        return run(cli + ["apply", *connection, "--plan", str(plan), "--digest", digest, "--receipt", str(receipt)] + (["--bootstrap"] if bootstrap else []), success)

    name = "network-product-test-http"
    def service_probe():
        return run(kube + ["get", "--raw=/api/v1/namespaces/default/services/" + name + ":8080/proxy/health"])

    def uid():
        return json.loads(run(kube + ["get", "service", name, "-n", "default", "-o", "json"]))["metadata"]["uid"]

    try:
        digest = prepare()
        apply("sha256:" + "0" * 64, success=False)
        apply(digest, success=False, bootstrap=False)
        original = plan.read_bytes()
        apply(digest)
        first_uid = uid()
        assert service_probe() == "first-install"
        apply(digest)
        assert uid() == first_uid

        spec["values"]["response"] = "updated-install"
        config.write_text(yaml.safe_dump(spec))
        digest = prepare()
        apply(digest)
        assert uid() == first_uid
        assert service_probe() == "updated-install"
        result = json.loads(receipt.read_text())
        assert result["delivery"] == "applied" and result["functionalVerification"] == "unverified"

        updated = plan.read_bytes()
        plan.write_bytes(original)
        apply("sha256:" + hashlib.sha256(original).hexdigest())
        assert uid() == first_uid and service_probe() == "first-install"
        plan.write_bytes(updated)
        apply("sha256:" + hashlib.sha256(updated).hexdigest())
        assert uid() == first_uid and service_probe() == "updated-install"

        # A plan authorized for another identity must fail without changing the
        # Service or its functional response, even with its correct digest.
        other = json.loads(plan.read_text())
        other["clusterUID"] = "different-cluster"
        plan.write_text(json.dumps(other))
        apply("sha256:" + hashlib.sha256(plan.read_bytes()).hexdigest(), success=False)
        assert uid() == first_uid and service_probe() == "updated-install"

        # Remove only the ownership label to model an existing platform writer.
        # Even a caller-approved plan cannot adopt that live object.
        run(kube + ["label", "configmap", name, "-n", "default", "networking.re8ch.com/customer-installation-"])
        digest = prepare()
        apply(digest, success=False)
        assert service_probe() == "updated-install"

        run(kube + ["label", "configmap", name, "-n", "default", "networking.re8ch.com/customer-installation=network-product-test"])
        run(kube + ["patch", "configmap", name, "-n", "default", "--type=merge", "--field-manager=customer-external-editor", "-p", '{"data":{"health":"external-writer"}}'])
        digest = prepare()
        apply(digest, success=False)
        live = json.loads(run(kube + ["get", "configmap", name, "-n", "default", "-o", "json"]))
        assert live["data"]["health"] == "external-writer"
        assert json.loads(receipt.read_text())["delivery"] == "failed-or-partial"
    finally:
        run(kube + ["delete", "role", "network-product-test-observer", "-n", "default", "--ignore-not-found"])
        run(kube + ["delete", "crd", "networkchecks.product-test.example.com", "--ignore-not-found"])
        run(kube + ["delete", "deployment,service,configmap", name, "-n", "default", "--ignore-not-found"])
