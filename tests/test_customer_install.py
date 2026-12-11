import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/releases"))
from chart_inputs import fetch_chart
from customer_install import OWNER, Target, InstallationError, ResourceVersionConflict, apply_owned, deliver, normalize, private_json


def configmap():
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "network-settings"}, "data": {"mode": "test"}}


def plan(objects=None):
    return {"version": 1, "installation": "customer-a", "namespace": "default", "clusterUID": "cluster-a",
            "objects": normalize(objects or [configmap()], "default", "customer-a")}


def test_customer_registry_is_independent_but_re8ch_registry_policy_remains(tmp_path):
    digest = "a" * 64
    (tmp_path / f"customer-a-{digest}.tgz").write_text("corrupt")
    lock = {"chart": {"oci": "oci://registry.customer.example/network/chart@sha256:" + "b" * 64, "sha256": digest}}
    with pytest.raises(ValueError, match="cached chart digest"):
        fetch_chart("customer-a", lock, tmp_path, tmp_path)
    with pytest.raises(ValueError, match="allowed OCI"):
        fetch_chart("customer-a", lock, tmp_path, tmp_path, allowed_registry="ghcr.io")


@pytest.mark.parametrize("change", [
    lambda o: o.update(kind="Secret"),
    lambda o: o["metadata"].update(namespace="other-customer"),
    lambda o: o["metadata"].update(annotations={"helm.sh/hook": "pre-install"}),
    lambda o: o.update(spec={"containers": [{"image": "nginx:latest"}]}),
])
def test_unsupported_chart_inputs_cannot_enter_a_customer_plan(change):
    obj = configmap()
    change(obj)
    with pytest.raises(ValueError):
        normalize([obj], "default", "customer-a")


def test_cluster_mismatch_rejects_before_resource_reads_or_writes():
    calls = []
    def run(argv, data):
        calls.append(argv)
        return json.dumps({"metadata": {"uid": "another-cluster"}})
    with pytest.raises(ValueError, match="another cluster"):
        deliver(plan(), Target("connection", "customer", run))
    assert len(calls) == 1 and "kubernetes" in calls[0]


def test_existing_platform_resources_are_not_adopted():
    calls = []
    def run(argv, data):
        calls.append(argv)
        if "kubernetes" in argv:
            return json.dumps({"metadata": {"uid": "cluster-a"}})
        return json.dumps({"metadata": {"uid": "existing", "resourceVersion": "5", "labels": {"app": "re8ch"}}})
    with pytest.raises(ValueError, match="another installation or writer"):
        deliver(plan(), Target("connection", "customer", run))
    assert all("create" not in c and "apply" not in c for c in calls)


def test_bootstrap_needs_explicit_authorization():
    role = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role", "metadata": {"name": "network-observer"}, "rules": []}
    target = Target("connection", "customer", lambda argv, data: json.dumps({"metadata": {"uid": "cluster-a"}}))
    with pytest.raises(ValueError, match="--bootstrap"):
        deliver(plan([role]), target)


def test_update_binds_uid_and_resource_version_and_does_not_force():
    calls = []
    live = {"metadata": {"uid": "owned-object", "resourceVersion": "42", "labels": {OWNER: "customer-a"}}}
    def run(argv, data):
        calls.append((argv, json.loads(data) if data else None))
        if "kubernetes" in argv:
            return json.dumps({"metadata": {"uid": "cluster-a"}})
        return json.dumps(live)
    result = deliver(plan(), Target("connection", "customer", run))
    writes = [(a, d) for a, d in calls if "apply" in a]
    assert writes
    assert all(d["metadata"]["uid"] == "owned-object" and d["metadata"]["resourceVersion"] == "42" for a, d in writes)
    assert all("--force-conflicts" not in a for a, d in writes)
    assert result["functionalVerification"] == "unverified"


def test_private_artifacts_are_not_world_readable(tmp_path):
    path = tmp_path / "plan.json"
    private_json(path, plan())
    assert path.stat().st_mode & 0o777 == 0o600


def test_quantities_are_normalized_before_create_and_immutable_replay():
    obj = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "client"}, "spec": {
        "containers": [{"name": "client", "resources": {"limits": {"cpu": 1, "memory": "32Mi"}}}]}}
    objects = normalize([obj], "default", "customer-a")
    assert objects[0]["spec"]["containers"][0]["resources"]["limits"]["cpu"] == "1"
    assert normalize(objects, "default", "customer-a") == objects


def test_controller_version_race_retries_without_changing_uid_or_forcing():
    calls = []
    version = 0
    failures = 0
    def run(argv, data):
        nonlocal version, failures
        obj = json.loads(data) if data else None
        calls.append((argv, obj))
        if "get" in argv:
            version += 1
            return json.dumps({"metadata": {"uid": "fixed-uid", "resourceVersion": str(version), "labels": {OWNER: "customer-a"}}})
        if "--dry-run=server" not in argv and failures == 0:
            failures += 1
            raise ResourceVersionConflict("changed")
        return "{}"
    target = Target("connection", "customer", run)
    retries = apply_owned(target, plan()["objects"][0], "customer-a", "test-manager", "fixed-uid")
    assert retries == 1
    writes = [(a, o) for a, o in calls if "apply" in a]
    assert all(o["metadata"]["uid"] == "fixed-uid" and "--force-conflicts" not in a for a, o in writes)
    assert len({o["metadata"]["resourceVersion"] for a, o in writes}) > 1


def test_version_refresh_rejects_resource_replacement():
    def run(argv, data):
        return json.dumps({"metadata": {"uid": "replaced-uid", "resourceVersion": "2", "labels": {OWNER: "customer-a"}}})
    with pytest.raises(InstallationError, match="replaced"):
        apply_owned(Target("connection", "customer", run), plan()["objects"][0], "customer-a", "test-manager", "original-uid")
