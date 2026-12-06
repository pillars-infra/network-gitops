import json
import uuid

import pytest

from test_ssa_release_executor import NOW, Runner, executor, materialize, prepare
from writer_control import validate


def test_suspend_fences_queued_publish_until_explicit_resume(tmp_path):
    contract, first, bundle = prepare(tmp_path)
    root = tmp_path / "state"
    runner = Runner()
    instance = executor.Executor(runner=runner, now=lambda: NOW, sleeper=lambda _: None)
    instance.reconcile(contract, first, bundle, root, verify_signature=False)
    original = executor.Store(root, "demo").state()
    _, suspend, _ = prepare(tmp_path, sequence=2, previous=original["appliedDigest"])
    suspend["action"] = "suspend"
    runner.calls.clear()
    instance.reconcile(contract, suspend, bundle, root, verify_signature=False)
    state = executor.Store(root, "demo").state()
    assert state["suspended"] is True
    assert state["appliedDigest"] == original["appliedDigest"]
    assert runner.calls == []
    _, publish, _ = prepare(tmp_path, sequence=3, previous=state["appliedDigest"])
    with pytest.raises(executor.Rejected, match="release is suspended"):
        instance.reconcile(contract, publish, bundle, root, verify_signature=False)
    assert runner.calls == []
    assert executor.Store(root, "demo").state() == state
    publish.update(action="resume", operationId=str(uuid.uuid4()))
    instance.reconcile(contract, publish, bundle, root, verify_signature=False)
    assert executor.Store(root, "demo").state()["suspended"] is False
    assert runner.calls == []
    _, next_publish, _ = prepare(tmp_path, sequence=4, previous=state["appliedDigest"])
    instance.reconcile(contract, next_publish, bundle, root, verify_signature=False)
    assert any(argv[:2] == ["kubectl", "apply"] for argv, _ in runner.calls)


@pytest.mark.parametrize("field,value", [("MODE", "publish"), ("MODE", "reuse"),
    ("EXECUTE", "false"), ("DRY_RUN", "true"), ("FORCE", "true"),
    ("RESET", "true"), ("FORCE_OBJECT", "apps/Deployment/demo/demo")])
def test_state_control_rejects_combined_mutations(field, value):
    inputs = {"STATE_ACTION": "suspend", "MODE": "reconcile", "EXECUTE": "true"}
    validate(inputs)
    inputs[field] = value
    with pytest.raises(ValueError):
        validate(inputs)


def test_only_explicit_control_can_resolve_suspended_accepted_bundle(tmp_path):
    import yaml
    contract, first, bundle = prepare(tmp_path)
    root = tmp_path / "state"
    instance = executor.Executor(runner=Runner(), now=lambda: NOW, sleeper=lambda _: None)
    instance.reconcile(contract, first, bundle, root, verify_signature=False)
    state = executor.Store(root, "demo").state()
    state.update(suspended=True, bundleReference="oci://ghcr.io/pillars-infra/network-gitops-release/demo")
    configmap = tmp_path / "cm.json"
    configmap.write_text(json.dumps({"metadata": {"name": "ssa-state-demo", "namespace": "demo"},
                                   "data": {"accepted-state.json": json.dumps(state)}}))
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.safe_dump(contract))
    with pytest.raises(ValueError, match="suspended"):
        materialize.accepted_bundle(configmap, path)
    assert materialize.accepted_bundle(configmap, path, control_action="resume")["digest"] == state["appliedDigest"]
    with pytest.raises(ValueError, match="unsupported"):
        materialize.accepted_bundle(configmap, path, control_action="reconcile")


@pytest.mark.parametrize("marker", ["sha256:" + "a" * 64, "", "invalid-marker"])
def test_native_handoff_blocks_reset_resume_and_legacy_state_hydration(tmp_path, marker):
    cm = tmp_path / "cm.json"
    cm.write_text(json.dumps({"metadata": {"annotations": {"infra.pillars.io/adoption-handoff": marker}}}))
    with pytest.raises(ValueError, match="handed off"):
        materialize.hydrate(cm, tmp_path / "state", "demo")
    assert not (tmp_path / "state").exists()


def test_suspend_protocol_receipt_is_bound_to_state_uid_and_version(tmp_path):
    contract, first, bundle = prepare(tmp_path)
    root = tmp_path / "state"
    instance = executor.Executor(runner=Runner(), now=lambda: NOW, sleeper=lambda _: None)
    instance.reconcile(contract, first, bundle, root, verify_signature=False)
    old = executor.Store(root, "demo").state()
    cm = {"metadata": {"name": "ssa-state-demo", "uid": str(uuid.uuid4()), "resourceVersion": "81"},
          "data": {"accepted-state.json": json.dumps(old)}}
    cm_path = tmp_path / "cm.json"
    cm_path.write_text(json.dumps(cm))
    _, suspend, _ = prepare(tmp_path, sequence=2, previous=old["appliedDigest"])
    suspend["action"] = "suspend"
    result = instance.reconcile(contract, suspend, bundle, root, verify_signature=False)
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(result))
    patch_path = tmp_path / "patch.json"
    materialize.state_patch(cm_path, root, "demo", result_path, patch_path)
    patch = json.loads(patch_path.read_text())
    assert patch["metadata"] == {"uid": cm["metadata"]["uid"], "resourceVersion": "81", "annotations": {
        "infra.pillars.io/handoff-protocol": "suspended-state-cas-marker/v1"}}
    assert json.loads(patch["data"]["accepted-state.json"])["appliedDigest"] == old["appliedDigest"]
    del cm["metadata"]["uid"]
    cm_path.write_text(json.dumps(cm))
    with pytest.raises(ValueError, match="ConfigMap UID"):
        materialize.state_patch(cm_path, root, "demo", result_path, patch_path)
