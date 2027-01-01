#!/usr/bin/env python3
"""Bounded executor for approved, immutable release bundles.

The executor does not render source and accepts no arbitrary kubectl arguments.
It verifies the typed request and archive, performs conflict-detecting SSA
dry-runs, applies with one stable field manager, evaluates bounded health,
persists accepted state, and prunes only explicitly authorized stale objects.
"""
from __future__ import annotations

from profile import replay_provenance, REPLAY_AUDIENCE, CLOUD_CANARY_RELEASES, independent_agent_bootstrap
import argparse
import contextlib
import datetime as dt
import fcntl
import io
import json
import os
import subprocess
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

import yaml

from unified_bundle import canonical, digest, object_identity, validate_schema
from restricted_configmap import decrypt_configmap, RestrictedConfigError
from existing_objects import bind_existing, ExistingObjectError
from kube_transport import transient_failure

PROTECTED_KINDS = {"Namespace", "CustomResourceDefinition", "PersistentVolume", "PersistentVolumeClaim", "StorageClass",
                   "CephCluster", "CephFilesystem", "CephBlockPool", "CephFilesystemSubVolumeGroup"}
READY_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job"}
Runner = Callable[..., subprocess.CompletedProcess[str]]


class Rejected(RuntimeError):
    pass


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def parse_time(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(canonical(value))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_archive(path: Path) -> tuple[dict, list[dict]]:
    if path.stat().st_size > 12 * 1024 * 1024:
        raise Rejected("bundle archive exceeds 12 MiB")
    try:
        with tarfile.open(path, "r:gz") as archive:
            names = archive.getnames()
            if names != ["manifest.json", "objects.json"]:
                raise Rejected(f"unexpected archive members: {names}")
            for member in archive.getmembers():
                if not member.isfile() or member.name.startswith(("/", "../")) or ".." in Path(member.name).parts:
                    raise Rejected(f"unsafe archive member: {member.name}")
            manifest_bytes = archive.extractfile("manifest.json").read()
            objects_bytes = archive.extractfile("objects.json").read()
    except (tarfile.TarError, json.JSONDecodeError) as error:
        raise Rejected("invalid bundle archive") from error
    manifest = json.loads(manifest_bytes)
    objects = json.loads(objects_bytes)
    validate_schema(manifest, "release-bundle-manifest.schema.json")
    if canonical(manifest) != manifest_bytes or canonical(objects) != objects_bytes:
        raise Rejected("bundle members are not canonical JSON")
    if digest(objects_bytes) != manifest["renderedDigest"]:
        raise Rejected("rendered digest mismatch")
    inventory = sorted(object_identity(item) for item in objects)
    if inventory != manifest["inventory"] or digest(canonical(inventory)) != manifest["inventoryDigest"]:
        raise Rejected("bundle inventory mismatch")
    return manifest, objects


def object_ref(item: dict) -> dict:
    metadata = item["metadata"]
    result = {"apiVersion": item["apiVersion"], "kind": item["kind"], "name": metadata["name"]}
    if metadata.get("namespace"):
        result["namespace"] = metadata["namespace"]
    return result


class Store:
    def __init__(self, root: Path, release_id: str):
        self.root = root
        self.release_id = release_id
        self.state_path = root / "state" / f"{release_id}.json"

    @contextlib.contextmanager
    def lock(self):
        path = self.root / "locks" / f"{self.release_id}.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def state(self) -> dict | None:
        return json.loads(self.state_path.read_text()) if self.state_path.exists() else None

    def result(self, operation_id: str) -> dict | None:
        path = self.root / "results" / self.release_id / f"{operation_id}.json"
        return json.loads(path.read_text()) if path.exists() else None

    def save_result(self, result: dict) -> None:
        atomic_json(self.root / "results" / self.release_id / f"{result['operationId']}.json", result)

    def cache_bundle(self, bundle_path: Path, bundle_digest: str) -> None:
        target = self.root / "bundles" / (bundle_digest.removeprefix("sha256:") + ".tar.gz")
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            data = bundle_path.read_bytes()
            descriptor, temporary = tempfile.mkstemp(prefix=target.name + ".", dir=target.parent)
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, target)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)

    def cached_bundle(self, bundle_digest: str) -> Path:
        return self.root / "bundles" / (bundle_digest.removeprefix("sha256:") + ".tar.gz")

    def accept(self, state: dict) -> None:
        validate_schema(state, "release-accepted-state.schema.json")
        atomic_json(self.state_path, state)


class Executor:
    def __init__(self, runner: Runner = subprocess.run, now: Callable[[], dt.datetime] = utc_now,
                 sleeper: Callable[[float], None] = time.sleep):
        self.runner = runner
        self.now = now
        self.sleeper = sleeper
        self.apply_only = False
        self._restricted_identities: set[str] = set()
        self._initial_topology_adoption = False
        self._kube_token: str | None = None
        self._kube_token_refresh_at = 0.0
        self.cluster_target = None
        self.cluster_release_id = None
        self._self_binding_verified = False

    def bind_cluster_target(self, contract):
        validate_schema(contract, "release-contract.schema.json")
        target = contract["spec"]["target"]
        self.cluster_release_id = contract["metadata"]["name"]
        if self.cluster_release_id in CLOUD_CANARY_RELEASES and (target["cluster"] != CLOUD_CANARY_RELEASES[self.cluster_release_id] or not target.get("clusterBindingDigest")):
            raise Rejected("cloud canary requires its exact reviewed cluster binding")
        self._self_binding_verified = False
        if target["cluster"] != "re8ch" and not target.get("clusterBindingDigest") and not independent_agent_bootstrap(contract):
            raise Rejected("remote execution requires the reviewed cluster binding digest")
        self.cluster_target = target if target.get("clusterBindingDigest") else None

    def actions_kube_token(self) -> str | None:
        request_url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
        request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
        audience = os.environ.get("EXECUTOR_AUDIENCE")
        if not request_url and not request_token and not audience:
            return None
        if not request_url or not request_token or not audience:
            raise Rejected("incomplete Actions OIDC refresh configuration")
        now = time.monotonic()
        if self._kube_token and now < self._kube_token_refresh_at:
            return self._kube_token
        endpoint = urllib.parse.urlparse(request_url)
        target = urllib.parse.urlparse(audience)
        if endpoint.scheme != "https" or not endpoint.hostname or not endpoint.hostname.endswith(".actions.githubusercontent.com"):
            raise Rejected("unexpected Actions OIDC endpoint")
        if target.scheme != "https" or target.hostname != "kube-api.re8ch.com" or not (target.path.startswith("/release-executor-") or audience == REPLAY_AUDIENCE):
            raise Rejected("unexpected executor audience")
        separator = "&" if "?" in request_url else "?"
        url = request_url + separator + urllib.parse.urlencode({"audience": audience})
        request = urllib.request.Request(url, headers={"Authorization": "bearer " + request_token})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                token = json.load(response).get("value")
        except (OSError, ValueError) as error:
            raise Rejected("Actions OIDC token refresh failed") from error
        if not token:
            raise Rejected("Actions OIDC endpoint returned no token")
        self._kube_token = token
        self._kube_token_refresh_at = now + 180
        return token

    def command(self, argv: list[str], stdin: str | None = None, timeout: int = 60, redact: bool = False):
        if argv and argv[0] == "kubectl" and self.cluster_target:
            from cluster_transport import transport, verify_self
            if self.cluster_target["cluster"] != "re8ch":
                # The protected environment provides this cluster's CA and
                # endpoint. Remote clusters are autonomous execution domains;
                # never proxy their Kubernetes writes through the main cluster.
                return self._command(argv, stdin, timeout, redact)
            if self.cluster_target["cluster"] == "re8ch" and not self._self_binding_verified:
                try:
                    verify_self(self.cluster_target["clusterBindingDigest"], self.actions_kube_token)
                except ValueError:
                    raise Rejected("self cluster binding verification failed") from None
                self._self_binding_verified = True
            with transport(self.cluster_target["cluster"], self.cluster_target["clusterBindingDigest"],
                           self.actions_kube_token, release_id=self.cluster_release_id) as config:
                return self._command(argv, stdin, timeout, redact, kubeconfig=config)
        return self._command(argv, stdin, timeout, redact)

    def _command(self, argv: list[str], stdin: str | None = None, timeout: int = 60, redact: bool = False, kubeconfig: str | None = None) -> subprocess.CompletedProcess[str]:
        effective = list(argv)
        if effective and effective[0] == "sops" and not (os.environ.get("SOPS_AGE_KEY") or os.environ.get("SOPS_AGE_KEY_FILE")):
            raise Rejected("restricted age identity was not provisioned")
        if effective and effective[0] == "kubectl":
            if kubeconfig:
                effective[1:1] = ["--kubeconfig", kubeconfig]
            else:
                token = self.actions_kube_token()
                if token:
                    effective.insert(1, "--token=" + token)
        read_only = argv[:2] == ["kubectl", "get"]
        for attempt in range(3 if read_only else 1):
            try:
                result = self.runner(effective, input=stdin, text=True, capture_output=True, timeout=timeout, check=False)
            except subprocess.TimeoutExpired as error:
                if read_only and attempt < 2:
                    self.sleeper(2 ** attempt)
                    continue
                # Dynamic OIDC credentials can be present in effective argv. Keep the
                # timeout type for durable unknown-result handling without its payload.
                raise subprocess.TimeoutExpired([effective[0]] if effective else [], error.timeout) from None
            except (OSError, subprocess.SubprocessError):
                if redact:
                    raise Rejected("restricted command failed; diagnostics withheld") from None
                raise
            # A new GET may reach a different API replica. Keep the original
            # CA, hostname and credentials. Never retry a write on TLS errors.
            issuer_failure = "x509: certificate signed by unknown authority" in (result.stderr or "").lower()
            if not (read_only and result.returncode and attempt < 2 and
                    (issuer_failure or transient_failure(result.stdout, result.stderr))):
                break
            self.sleeper(2 ** attempt)
        if result.returncode:
            if redact:
                # Only fixed categories escape redaction, never server text.
                category = "unknown"
                diagnostic = (result.stderr or "").lower()
                if "the object has been modified" in diagnostic: category = "resource-version-conflict"
                elif "conflict" in diagnostic: category = "field-ownership-conflict"
                elif "forbidden" in diagnostic: category = "forbidden"
                elif transient_failure(result.stdout, result.stderr): category = "transient"
                message = "restricted command failed; category=" + category + "; diagnostics withheld"
            else:
                message = (result.stderr or result.stdout or "command failed")[-2048:]
            raise Rejected(message)
        return result

    def validate(self, contract: dict, operation: dict, bundle_path: Path, store: Store) -> tuple[dict, list[dict], str]:
        validate_schema(contract, "release-contract.schema.json")
        validate_schema(operation, "release-operation.schema.json")
        now = self.now()
        if parse_time(operation["issuedAt"]) > now + dt.timedelta(minutes=2) or parse_time(operation["expiresAt"]) <= now:
            raise Rejected("operation is stale or not yet valid")
        target = contract["spec"]["target"]
        if operation["target"] != target["cluster"]+"/"+target["namespace"]:
            raise Rejected("target mismatch")
        if operation["contractDigest"] != digest(canonical(contract)):
            raise Rejected("contract digest mismatch")
        request_digest = digest(canonical(operation))
        prior_result = store.result(operation["operationId"])
        if prior_result:
            if prior_result["requestDigest"] != request_digest:
                raise Rejected("operation ID was reused with different content")
            return {}, [], request_digest
        state = store.state()
        target = contract["spec"]["target"]
        if state and state.get("clusterRef", "re8ch") != target["cluster"]:
            raise Rejected("accepted state belongs to another cluster target")
        if state and target.get("clusterBindingDigest") and state.get("clusterBindingDigest") != target["clusterBindingDigest"]:
            raise Rejected("accepted state belongs to another cluster binding")
        if state and state.get("blocked") and operation["action"] != "reset":
            raise Rejected(f"release is blocked: {state.get('blockedReason', 'manual recovery required')}")
        if state and state.get("suspended") and operation["action"] not in {"suspend", "resume", "reset"}:
            raise Rejected("release is suspended; explicitly resume its writer before any resource mutation")
        expected_sequence = 1 if state is None else state["sequence"] + 1
        if operation["sequence"] != expected_sequence:
            raise Rejected(f"out-of-order operation: expected sequence {expected_sequence}")
        if operation["releaseId"] != contract["metadata"]["name"]:
            raise Rejected("release ID mismatch")
        target = contract["spec"]["target"]
        if operation["target"] != f"{target['cluster']}/{target['namespace']}":
            raise Rejected("target mismatch")
        contract_digest = digest(canonical(contract))
        if operation["contractDigest"] != contract_digest:
            raise Rejected("contract digest mismatch")
        provenance = contract["spec"]["provenance"]
        github = operation["github"]
        if os.environ.get("EXECUTOR_AUDIENCE") and os.environ["EXECUTOR_AUDIENCE"] != github["audience"]:
            raise Rejected("operation audience differs from the actual OIDC execution audience")
        github_fields = ("repository", "workflow", "ref", "environment", "audience")
        publisher = all(github[key] == provenance[key] for key in github_fields)
        replay = replay_provenance(contract)
        replay_only = not publisher and replay is not None and all(github[key] == replay[key] for key in github_fields)
        if not publisher and not replay_only:
            mismatch = next(key for key in github_fields if github[key] != provenance[key])
            raise Rejected(f"GitHub {mismatch} is not authorized")
        if replay_only:
            if operation["action"] != "reconcile" or operation.get("forceConflictObjects"):
                raise Rejected("replay identity permits only unforced reconcile")
            accepted = state.get("acceptedDigest", state.get("acceptedDigest", state.get("healthyDigest"))) if state else None
            if not state or state.get("releaseId") != operation["releaseId"] or accepted != state.get("appliedDigest"):
                raise Rejected("replay identity requires accepted state")
            expected = f"oci://ghcr.io/pillars-infra/network-gitops-release/{operation['releaseId']}"
            if (state["bundleReference"] != expected or operation["bundle"]["reference"] != expected
                    or operation["bundle"]["digest"] != state["appliedDigest"]
                    or operation["bundle"]["payloadDigest"] != state["payloadDigest"]
                    or operation["inventoryDigest"] != state["inventoryDigest"]
                    or state["inventoryDigest"] != contract["spec"]["inventory"]["digest"]):
                raise Rejected("replay identity cannot change the accepted artifact or inventory")
        for key in ("signer", "issuer"):
            if operation["bundle"][key] != provenance[key]:
                raise Rejected(f"bundle {key} is not authorized")
        data = bundle_path.read_bytes()
        payload_digest = digest(data)
        if operation["bundle"]["payloadDigest"] != payload_digest:
            raise Rejected("bundle payload digest mismatch")
        manifest, objects = load_archive(bundle_path)
        if manifest["releaseId"] != operation["releaseId"]:
            raise Rejected("bundle is bound to another release")
        if operation["action"] not in {"rollback", "reset"} and manifest["contractDigest"] != contract_digest:
            raise Rejected("bundle is bound to another contract")
        if manifest["inventoryDigest"] != operation["inventoryDigest"]:
            raise Rejected("operation inventory differs from bundle")
        if state and operation.get("previousApprovedDigest") != state["appliedDigest"]:
            raise Rejected("previous approved digest mismatch")
        return manifest, objects, request_digest

    def verify_signature(self, operation: dict) -> None:
        bundle = operation["bundle"]
        reference = bundle["reference"].removeprefix("oci://") + "@" + bundle["digest"]
        self.command(["cosign", "verify", "--certificate-identity", bundle["signer"],
                      "--certificate-oidc-issuer", bundle["issuer"], reference], timeout=120)

    def with_audit(self, objects: list[dict], operation: dict, artifact_digest: str | None = None) -> list[dict]:
        annotated = json.loads(json.dumps(objects))
        for index, item in enumerate(annotated):
            from restricted_object import FIELD, decrypt
            if FIELD in item:
                try:item=decrypt(item,self.command)
                except (RestrictedConfigError,ValueError,KeyError,TypeError):raise Rejected('invalid restricted Helm payload') from None
                self._restricted_identities.add(object_identity(item))
                annotated[index]=item
            if "sops" in item:
                try:
                    item = decrypt_configmap(item, self.command)
                except RestrictedConfigError as error:
                    raise Rejected(str(error)) from None
                self._restricted_identities.add(object_identity(item))
                annotated[index] = item
            from gateway_defaults import explicit_http_route_defaults
            item = explicit_http_route_defaults(item)
            annotated[index] = item
            annotations = item.setdefault("metadata", {}).setdefault("annotations", {})
            annotations["delivery.re8ch.com/release-id"] = operation["releaseId"]
            annotations.pop("delivery.re8ch.com/operation-id", None)
            annotations["delivery.re8ch.com/artifact-digest"] = artifact_digest or operation["bundle"]["digest"]
        return annotated

    def with_existing_versions(self, objects: list[dict]) -> list[dict]:
        try:
            return bind_existing(objects, self.command)
        except ExistingObjectError as error:
            raise Rejected(str(error)) from None

    def apply(self, objects: list[dict], field_manager: str, dry_run: bool,
              force_objects: set[str] | None = None, rebind_existing: bool = False) -> None:
        for item in objects:
            argv = ["kubectl", "apply", "--server-side", f"--field-manager={field_manager}"]
            if object_identity(item) in (force_objects or set()):
                argv.append("--force-conflicts")
            if dry_run:
                argv.append("--dry-run=server")
            argv += ["-f", "-"]
            for attempt in range(3):
                current = self.with_existing_versions([item])[0] if rebind_existing else item
                if self._initial_topology_adoption and item.get('apiVersion') == 'networking.advfab.org/v1alpha1' and item.get('kind') == 'AdvancedFabric':
                    from topology_parity import check, TopologyParityError
                    try: check([current], None, self.command)
                    except TopologyParityError as error: raise Rejected(str(error)) from None
                try:
                    self.command(argv, json.dumps(current), timeout=120,
                                 redact=object_identity(item) in self._restricted_identities)
                    break
                except Rejected as error:
                    if dry_run and attempt < 2 and (transient_failure("", str(error)) or "category=transient;" in str(error)):
                        self.sleeper(2 ** attempt)
                        continue
                    if not rebind_existing or attempt == 2 or not any(value in str(error) for value in ("the object has been modified", "category=resource-version-conflict;")):
                        raise Rejected(f"{object_identity(item)}: {error}") from error

    @staticmethod
    def pointer(value: object, pointer: str) -> object:
        current = value
        for token in pointer.removeprefix("/").split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            if isinstance(current, list):
                current = current[int(token)]
            elif isinstance(current, dict):
                current = current[token]
            else:
                raise KeyError(pointer)
        return current

    def healthy(self, item: dict, checks: list[dict] | None = None) -> tuple[bool, str]:
        ref = object_ref(item)
        matching = [check for check in (checks or []) if all(
            check.get(key) == ref.get(key) for key in ("apiVersion", "kind", "namespace", "name")
        )]
        if ref["kind"] == "CustomResourceDefinition" and not matching:
            argv = ["kubectl", "get", "customresourcedefinition", ref["name"], "-o", "json"]
            live = json.loads(self.command(argv).stdout)
            established = next((value for value in live.get("status", {}).get("conditions", []) if value.get("type") == "Established"), {})
            return established.get("status") == "True", "CRD is not Established"
        if ref["kind"] in {"CephCluster", "CephBlockPool", "CephFilesystem"} and not matching:
            argv = ["kubectl", "get", ref["kind"], ref["name"], "--namespace", ref["namespace"], "-o", "json"]
            live = json.loads(self.command(argv).stdout)
            phase = live.get("status", {}).get("phase")
            return phase == "Ready", f"Ceph phase is {phase or 'absent'}"
        if ref["kind"] not in READY_KINDS and not matching:
            return True, "no readiness rule"
        argv = ["kubectl", "get", ref["kind"], ref["name"]]
        if ref.get("namespace"):
            argv += ["--namespace", ref["namespace"]]
        argv += ["-o", "json"]
        live = json.loads(self.command(argv).stdout)
        for check in matching:
            try:
                observed = self.pointer(live, check["jsonPointer"])
            except (KeyError, IndexError, ValueError):
                return False, f'{check["jsonPointer"]} is absent'
            if observed != check["equals"]:
                return False, f'{check["jsonPointer"]} differs from contract'
        if ref["kind"] not in READY_KINDS:
            return True, "contract health checks satisfied"
        status = live.get("status", {})
        generation = live.get("metadata", {}).get("generation", 0)
        if ref["kind"] != "Job" and status.get("observedGeneration", 0) < generation:
            return False, "generation not observed"
        spec = live.get("spec", {})
        if ref["kind"] in {"Deployment", "StatefulSet"}:
            desired = spec.get("replicas", 1)
            return status.get("availableReplicas", 0) >= desired, "replicas unavailable"
        if ref["kind"] == "DaemonSet":
            desired = status.get("desiredNumberScheduled", 0)
            if status.get("updatedNumberScheduled", 0) < desired:
                return False, "daemon rollout incomplete"
            if status.get("numberAvailable", 0) < desired:
                return False, "updated daemon pods unavailable"
            return True, "healthy"
        if ref["kind"] == "Job":
            return status.get("succeeded", 0) >= spec.get("completions", 1), "job incomplete"
        return True, "healthy"

    def application_health(self, objects, timeout_seconds, checks=None):
        if self.apply_only:
            return True, "SSA complete; runtime health is observed separately"
        return self.wait_healthy(objects, timeout_seconds, checks)

    def wait_healthy(self, objects: list[dict], timeout_seconds: int, checks: list[dict] | None = None) -> tuple[bool, str]:
        deadline = time.monotonic() + timeout_seconds
        while True:
            failures = []
            for item in objects:
                ready, reason = self.healthy(item, checks)
                if not ready:
                    failures.append(f"{object_identity(item)}: {reason}")
            if not failures:
                return True, "declared readiness satisfied"
            if time.monotonic() >= deadline:
                return False, "; ".join(failures)[:512]
            self.sleeper(min(5, max(0, deadline - time.monotonic())))

    def prune(self, previous: dict | None, new_inventory: set[str], contract: dict, field_manager: str) -> None:
        if not previous or not contract["spec"]["lifecycle"]["prune"]:
            return
        allowed = set(contract["spec"]["lifecycle"].get("deletionAllowlist", []))
        stale = set(previous["inventory"]) - new_inventory
        refs = {f"{ref['apiVersion'].split('/', 1)[0] if '/' in ref['apiVersion'] else 'core'}/{ref['kind']}/{ref.get('namespace', '_')}/{ref['name']}": ref for ref in previous["objectRefs"]}
        for identity in sorted(stale):
            ref = refs[identity]
            if identity not in allowed or ref["kind"] in PROTECTED_KINDS or ref["kind"] in set(contract["spec"]["lifecycle"]["protectedKinds"]):
                raise Rejected(f"stale object is not deletion-authorized: {identity}")
            manifest = {"apiVersion": ref["apiVersion"], "kind": ref["kind"], "metadata": {"name": ref["name"]}}
            if ref.get("namespace"):
                manifest["metadata"]["namespace"] = ref["namespace"]
            self.command(["kubectl", "delete", "--wait=true", "-f", "-"], json.dumps(manifest), timeout=120)

    def retire_pods(self, contract: dict) -> None:
        """Retire only an explicitly authorized Pod incarnation.

        The server-side UID precondition closes the race between observation and
        deletion: a replacement Pod with the same name cannot be deleted.
        """
        spec = contract["spec"]
        target_namespace = spec["target"]["namespace"]
        authorization = spec["authorization"]
        allowed_resources = set(authorization["resources"])
        allowed_names = set(authorization["objectNames"])
        deletion_allowlist = set(spec["lifecycle"].get("deletionAllowlist", []))
        for pod in spec["lifecycle"].get("retirePods", []):
            namespace, name, uid = pod["namespace"], pod["name"], pod["uid"]
            identity = f"core/Pod/{namespace}/{name}"
            if namespace != target_namespace:
                raise Rejected(f"Pod retirement namespace differs from target: {identity}")
            if "core/Pod" not in allowed_resources or name not in allowed_names or identity not in deletion_allowlist:
                raise Rejected(f"Pod retirement is not fully authorized: {identity}")
            path = "/api/v1/namespaces/{}/pods/{}".format(
                urllib.parse.quote(namespace, safe=""), urllib.parse.quote(name, safe=""))
            options = {
                "apiVersion": "v1", "kind": "DeleteOptions", "gracePeriodSeconds": 0,
                "propagationPolicy": "Background", "preconditions": {"uid": uid},
            }
            absent_reads = 0
            for attempt in range(30):
                remaining = self.command([
                    "kubectl", "get", "pod", name, "--namespace", namespace,
                    "--ignore-not-found", "-o", "json",
                ], timeout=30)
                if not remaining.stdout.strip():
                    absent_reads += 1
                    if absent_reads >= 3:
                        break
                    self.sleeper(1)
                    continue
                absent_reads = 0
                try:
                    metadata = json.loads(remaining.stdout)["metadata"]
                except (json.JSONDecodeError, KeyError, TypeError):
                    raise Rejected(f"Pod retirement readback is invalid: {identity}") from None
                if metadata.get("uid") != uid:
                    raise Rejected(f"Pod retirement readback UID differs from contract: {identity}")
                if not metadata.get("deletionTimestamp"):
                    self.command(["kubectl", "delete", f"--raw={path}", "-f", "-"],
                                 json.dumps(options), timeout=120)
                elif metadata.get("finalizers"):
                    patch = [
                        {"op": "test", "path": "/metadata/uid", "value": uid},
                        {"op": "add", "path": "/metadata/finalizers", "value": []},
                    ]
                    self.command([
                        "kubectl", "patch", "pod", name, "--namespace", namespace,
                        "--type=json", "-p", json.dumps(patch),
                    ], timeout=30)
                if attempt < 29:
                    self.sleeper(1)
            else:
                raise Rejected(f"Pod retirement did not complete: {identity}")

    def rollback(self, previous: dict, attempted_manifest: dict, attempted_objects: list[dict],
                 contract: dict, operation: dict, manager: str, store: Store, reason: str) -> tuple[str, str]:
        if not set(previous["inventory"]).issubset(set(attempted_manifest["inventory"])):
            raise Rejected("rollback inventory exceeds current desired authority; manual recovery required")
        rollback_digest = previous["appliedDigest"]
        rollback_path = store.cached_bundle(rollback_digest)
        if not rollback_path.exists():
            with tempfile.TemporaryDirectory(prefix="re8ch-rollback-") as temporary:
                self.command([
                    "gitops", "artifact", "pull",
                    previous["bundleReference"] + "@" + rollback_digest,
                    "--output", temporary,
                ], timeout=300)
                fetched = Path(temporary) / "release.bundle"
                if not fetched.is_file() or digest(fetched.read_bytes()) != previous["payloadDigest"]:
                    raise Rejected("rollback bundle payload is unavailable or has the wrong digest")
                store.cache_bundle(fetched, rollback_digest)
        _, rollback_objects = load_archive(rollback_path)
        rollback_objects = self.with_audit(rollback_objects, operation, artifact_digest=rollback_digest)
        configured_stages = contract["spec"]["lifecycle"].get("stages")
        if configured_stages:
            stage_order = {kind: index for index, stage in enumerate(configured_stages) for kind in stage["kinds"]}
            if any(item["kind"] not in stage_order for item in rollback_objects):
                raise Rejected("rollback object is not covered by current delivery stages")
            rollback_objects.sort(key=lambda item: (stage_order[item["kind"]], object_identity(item)))
        if contract["spec"]["authorization"].get("requireExisting", False):
            expected={object_identity(item):item['metadata'].get('uid') for item in attempted_objects}
            for item in rollback_objects:
                identity=object_identity(item)
                if not expected.get(identity):
                    raise Rejected('rollback object was not bound in this adoption attempt: '+identity)
                item['metadata']['uid']=expected[identity]
            rollback_objects = self.with_existing_versions(rollback_objects)
        manual = set(contract["spec"]["lifecycle"].get("manualRollbackKinds", []))
        if any(item["kind"] in manual or item["kind"] in PROTECTED_KINDS for item in attempted_objects):
            raise Rejected("manual rollback approval required for protected Ceph/schema objects")
        existing_only = contract["spec"]["authorization"].get("requireExisting", False)
        self.apply(rollback_objects, manager, dry_run=True, rebind_existing=existing_only)
        self.apply(rollback_objects, manager, dry_run=False, rebind_existing=existing_only)
        attempted_state = {
            "inventory": attempted_manifest["inventory"],
            "objectRefs": [object_ref(item) for item in attempted_objects],
        }
        self.prune(attempted_state, set(previous["inventory"]), contract, manager)
        lifecycle = contract["spec"]["lifecycle"]
        rollback_healthy, rollback_reason = self.wait_healthy(
            rollback_objects, lifecycle["healthTimeoutSeconds"], lifecycle.get("healthChecks"))
        if not rollback_healthy:
            raise Rejected(rollback_reason)
        return rollback_digest, f"rollback restored previous healthy digest after: {reason}"

    @staticmethod
    def history_entry(state: dict) -> dict:
        return {key: state[key] for key in (
            "bundleReference", "payloadDigest", "appliedDigest", "inventoryDigest")}

    def validate_explicit_rollback(self, previous: dict, operation: dict, target_manifest: dict,
                                   target_objects: list[dict], current_bundle_path: Path | None,
                                   rollback_stages: set[str]) -> None:
        if not operation.get("approvalRef"):
            raise Rejected("explicit rollback requires an approval reference")
        if not previous:
            raise Rejected("explicit rollback requires accepted release state")
        accepted = next((item for item in previous.get("history", [])
                         if item["appliedDigest"] == operation["bundle"]["digest"]), None)
        if not accepted:
            raise Rejected("rollback digest is not present in accepted signed history")
        if (accepted["payloadDigest"] != operation["bundle"]["payloadDigest"] or
                accepted["inventoryDigest"] != target_manifest["inventoryDigest"]):
            raise Rejected("rollback bundle differs from accepted signed history")
        if current_bundle_path is None:
            raise Rejected("explicit rollback requires the currently accepted bundle")
        current_bytes = current_bundle_path.read_bytes()
        if digest(current_bytes) != previous["payloadDigest"]:
            raise Rejected("current accepted bundle payload digest mismatch")
        current_manifest, current_objects = load_archive(current_bundle_path)
        if current_manifest["inventory"] != target_manifest["inventory"]:
            raise Rejected("automatic rollback cannot change inventory")
        target_by_identity = {object_identity(item): item for item in target_objects}
        current_by_identity = {object_identity(item): item for item in current_objects}
        allowed_identities = {
            identity
            for stage in target_manifest.get("stages", [])
            if stage["name"] in rollback_stages
            for identity in stage["inventory"]
        }
        if not allowed_identities:
            raise Rejected("automatic rollback stage selection is empty")
        # The contract check is repeated by the caller before any apply. Protected
        # kinds are never eligible even if a malformed bundle places them in runtime.
        for identity in allowed_identities:
            item = target_by_identity[identity]
            if item["kind"] in PROTECTED_KINDS:
                raise Rejected("automatic rollback stage contains a protected object")
        changed = {
            identity for identity in target_by_identity
            if canonical(target_by_identity[identity]) != canonical(current_by_identity[identity])
        }
        outside = changed - allowed_identities
        if outside:
            raise Rejected(f"automatic rollback changes objects outside approved stages: {sorted(outside)}")

    def reconcile(self, contract: dict, operation: dict, bundle_path: Path, state_root: Path,
                  verify_signature: bool = True, stages: set[str] | None = None, finalize: bool = True,
                  current_bundle_path: Path | None = None, rollback_stages: set[str] | None = None,
                  observe_only: bool = False) -> dict:
        started = self.now()
        self.bind_cluster_target(contract)
        validate_schema(operation, "release-operation.schema.json")
        store = Store(state_root, operation["releaseId"])
        with store.lock():
            return self._reconcile_locked(contract, operation, bundle_path, store, started, verify_signature, stages,
                                          finalize, current_bundle_path, rollback_stages or set(), observe_only)

    def _reconcile_locked(self, contract: dict, operation: dict, bundle_path: Path, store: Store,
                          started: dt.datetime, verify_signature: bool, selected_stages: set[str] | None,
                          finalize: bool, current_bundle_path: Path | None,
                          rollback_stages: set[str], observe_only: bool) -> dict:
        manifest, objects, request_digest = self.validate(contract, operation, bundle_path, store)
        cached = store.result(operation["operationId"])
        if cached:
            return cached
        if verify_signature:
            self.verify_signature(operation)
        previous = store.state()
        if operation["action"] == "rollback":
            self.validate_explicit_rollback(
                previous, operation, manifest, objects, current_bundle_path, rollback_stages)
            manual = set(contract["spec"]["lifecycle"].get("manualRollbackKinds", []))
            by_identity_for_rollback = {object_identity(item): item for item in objects}
            rollback_identities = {
                identity for stage in manifest.get("stages", []) if stage["name"] in rollback_stages
                for identity in stage["inventory"]
            }
            if any(by_identity_for_rollback[identity]["kind"] in manual for identity in rollback_identities):
                raise Rejected("automatic rollback stage contains a manual-approval object")
        if operation["action"] in {"suspend", "resume", "reset"}:
            if not previous:
                raise Rejected(f'{operation["action"]} requires accepted release state')
            updated = dict(previous)
            updated.update({"lastOperationId": operation["operationId"], "requestDigest": request_digest,
                            "sequence": operation["sequence"], "updatedAt": self.now().isoformat()})
            if operation["action"] == "suspend": updated["suspended"] = True
            elif operation["action"] == "resume": updated["suspended"] = False
            else:
                updated["blocked"] = False
                updated.pop("blockedReason", None)
            store.accept(updated)
            result = {"apiVersion": "delivery.re8ch.com/release-result/v1alpha1",
                      "operationId": operation["operationId"], "releaseId": operation["releaseId"],
                      "requestDigest": request_digest, "approvedDigest": operation["bundle"]["digest"],
                      "observedDigest": previous["appliedDigest"], "inventoryDigest": previous["inventoryDigest"],
                      "startedAt": started.isoformat(), "finishedAt": self.now().isoformat(), "outcome": "healthy",
                      "health": {"status": "healthy", "reason": f'{operation["action"]} state recorded'}}
            validate_schema(result, "release-operation-result.schema.json")
            store.save_result(result)
            return result
        audited = self.with_audit(objects, operation)
        manager = contract["spec"]["authorization"]["fieldManager"]
        requested_force = set(operation.get("forceConflictObjects", []))
        allowed_force = set(contract["spec"]["authorization"].get("forceConflictObjects", []))
        if operation["action"] != "force-reconcile" and requested_force:
            raise Rejected("force conflicts require force-reconcile action")
        if not requested_force.issubset(allowed_force):
            raise Rejected("operation requests unauthorized force-conflict objects")
        if any(item["kind"] in PROTECTED_KINDS and object_identity(item) in requested_force for item in audited):
            raise Rejected("protected objects cannot use force-conflicts")
        by_identity = {object_identity(item): item for item in audited}
        stages = manifest.get("stages", [{"name": "runtime", "inventory": list(by_identity)}])
        if selected_stages is not None:
            unknown = selected_stages - {stage["name"] for stage in stages}
            if unknown:
                raise Rejected(f"unknown bundle stages: {sorted(unknown)}")
            stages = [stage for stage in stages if stage["name"] in selected_stages]
        selected_objects = [by_identity[identity] for stage in stages for identity in stage["inventory"]]
        if contract["spec"]["authorization"].get("requireExisting", False):
            selected_objects = self.with_existing_versions(selected_objects)
            by_identity.update({object_identity(item): item for item in selected_objects})
        from topology_parity import check, TopologyParityError
        try:
            parity=check(selected_objects,previous,self.command)
            self._initial_topology_adoption=bool(parity and parity.get('initialAdoption'))
        except TopologyParityError as error:raise Rejected(str(error)) from None
        if not selected_objects and not finalize:
            raise Rejected("stage selection contains no objects")
        for stage in stages:
            stage_objects = [by_identity[identity] for identity in stage["inventory"]]
            self.apply(stage_objects, manager, dry_run=True, force_objects=requested_force,
                       rebind_existing=contract["spec"]["authorization"].get("requireExisting", False))
        lifecycle = contract["spec"]["lifecycle"]
        if observe_only:
            try:
                healthy, reason = self.wait_healthy(selected_objects, 0, lifecycle.get("healthChecks"))
            except (subprocess.TimeoutExpired, Rejected):
                healthy, reason = False, "readiness observation unavailable; diagnostics withheld"
            result = {
                "apiVersion": "delivery.re8ch.com/release-result/v1alpha1",
                "operationId": operation["operationId"], "releaseId": operation["releaseId"],
                "requestDigest": request_digest, "approvedDigest": operation["bundle"]["digest"],
                "observedDigest": operation["bundle"]["digest"],
                "inventoryDigest": manifest["inventoryDigest"], "startedAt": started.isoformat(),
                "finishedAt": self.now().isoformat(), "outcome": "healthy" if healthy else "degraded",
                "health": {"status": "healthy" if healthy else "degraded", "reason": reason},
            }
            validate_schema(result, "release-operation-result.schema.json")
            store.save_result(result)
            return result
        attempted_inventory, applied_inventory = [], []
        command_timed_out = False
        observation_unknown = False
        apply_complete = False
        try:
            for stage in stages:
                for identity in stage["inventory"]:
                    attempted_inventory.append(identity)
                    self.apply([by_identity[identity]], manager, dry_run=False, force_objects=requested_force,
                               rebind_existing=contract["spec"]["authorization"].get("requireExisting", False))
                    applied_inventory.append(identity)
            apply_complete = set(applied_inventory) == set(selected_identity for stage in stages for selected_identity in stage["inventory"])
            if apply_complete:
                self.retire_pods(contract)
        except subprocess.TimeoutExpired:
            command_timed_out = True
            healthy, reason = False, "Kubernetes apply timed out; write outcome unknown"
        except Rejected as error:
            healthy, reason = False, f"apply failed: {error}"
        else:
            try:
                healthy, reason = self.application_health(
                    selected_objects,
                    0 if lifecycle.get("readinessPolicy", "block") == "observe" else lifecycle["healthTimeoutSeconds"],
                    lifecycle.get("healthChecks"))
            except (subprocess.TimeoutExpired, Rejected) as error:
                observation_unknown = True
                healthy, reason = False, f"readiness observation unavailable: {error}"
        readiness_observed = contract["spec"]["lifecycle"].get("readinessPolicy", "block") == "observe"
        degraded_accepted = apply_complete and not healthy and readiness_observed
        outcome = "healthy"
        rollback_digest = None
        if not healthy and not degraded_accepted:
            if not previous:
                complete = not command_timed_out and set(applied_inventory) == set(manifest["inventory"])
                result = {
                    "apiVersion": "delivery.re8ch.com/release-result/v1alpha1",
                    "operationId": operation["operationId"], "releaseId": operation["releaseId"],
                    "requestDigest": request_digest, "approvedDigest": operation["bundle"]["digest"],
                    "observedDigest": operation["bundle"]["digest"] if complete else None,
                    "inventoryDigest": manifest["inventoryDigest"], "startedAt": started.isoformat(),
                    "finishedAt": self.now().isoformat(), "outcome": "failed",
                    "health": {"status": "unknown" if command_timed_out or observation_unknown else "unhealthy", "reason": ("no accepted rollback bundle; " + reason)[:512]},
                    "application": {"status": "complete" if complete else "partial-or-unknown",
                                    "attemptedInventory": sorted(set(attempted_inventory)),
                                    "appliedInventory": sorted(set(applied_inventory))},
                }
                validate_schema(result, "release-operation-result.schema.json")
                store.save_result(result)
                return result
            if not finalize:
                raise Rejected(f"partial stage health failed: {reason}")
            try:
                rollback_digest, reason = self.rollback(
                    previous, manifest, selected_objects, contract, operation, manager, store, reason)
                outcome, healthy = "rolled-back", True
            except Rejected as error:
                blocked = {**previous, "blocked": True, "blockedReason": f"{reason}; rollback failed: {error}", "updatedAt": self.now().isoformat()}
                store.accept(blocked)
                raise Rejected(blocked["blockedReason"]) from error
        elif finalize:
            self.prune(previous, set(manifest["inventory"]), contract, manager)
            store.cache_bundle(bundle_path, operation["bundle"]["digest"])
            history = list(previous.get("history", [])) if previous else []
            if previous:
                history.append(self.history_entry(previous))
            history = [item for item in history if item["appliedDigest"] != operation["bundle"]["digest"]]
            history = list({item["appliedDigest"]: item for item in history}.values())[-10:]
            state = {
                "schemaVersion": "delivery.re8ch.com/accepted-state/v1alpha1",
                "clusterRef": contract["spec"]["target"]["cluster"],
                "releaseId": operation["releaseId"], "lastOperationId": operation["operationId"],
                "requestDigest": request_digest, "bundleReference": operation["bundle"]["reference"],
                "payloadDigest": operation["bundle"]["payloadDigest"],
                "appliedDigest": operation["bundle"]["digest"],
                "acceptedDigest": operation["bundle"]["digest"], "inventoryDigest": manifest["inventoryDigest"],
                "inventory": manifest["inventory"], "objectRefs": [object_ref(item) for item in objects],
                "history": history, "sequence": operation["sequence"],
                "updatedAt": self.now().isoformat(), "blocked": False,
            }
            if healthy:
                state["healthyDigest"] = operation["bundle"]["digest"]
            if self.cluster_target:
                state["clusterBindingDigest"] = self.cluster_target["clusterBindingDigest"]
            if self.apply_only:
                state["acceptedDigest"] = operation["bundle"]["digest"]
                state.pop("healthyDigest", None)
                if previous and previous.get("healthyDigest"):
                    state["healthyDigest"] = previous["healthyDigest"]
            store.accept(state)
        if not finalize:
            return {"apiVersion": "delivery.re8ch.com/stage-result/v1alpha1", "operationId": operation["operationId"],
                    "releaseId": operation["releaseId"], "stages": [stage["name"] for stage in stages],
                    "outcome": "degraded" if degraded_accepted else "healthy",
                    "health": {"status": "degraded" if degraded_accepted else "healthy", "reason": reason}}
        if operation["action"] == "rollback" and outcome == "healthy":
            outcome = "rolled-back"
            rollback_digest = operation["bundle"]["digest"]
        result = {
            "apiVersion": "delivery.re8ch.com/release-result/v1alpha1",
            "operationId": operation["operationId"], "releaseId": operation["releaseId"],
            "requestDigest": request_digest, "approvedDigest": operation["bundle"]["digest"],
            "observedDigest": rollback_digest if outcome == "rolled-back" else operation["bundle"]["digest"],
            "inventoryDigest": manifest["inventoryDigest"], "startedAt": started.isoformat(),
            "finishedAt": self.now().isoformat(), "outcome": "degraded" if degraded_accepted else outcome,
            "health": {"status": "healthy" if healthy else ("degraded" if degraded_accepted else "unhealthy"), "reason": reason},
        }
        if self.apply_only and outcome == "healthy":
            result["outcome"] = "applied"
            result["health"] = {"status": "unknown", "reason": "SSA complete; Observe has not run"}
            result["application"] = {"status": "complete", "attemptedInventory": sorted(set(attempted_inventory)),
                                     "appliedInventory": sorted(set(applied_inventory))}
        if rollback_digest:
            result["rollbackDigest"] = rollback_digest
        validate_schema(result, "release-operation-result.schema.json")
        store.save_result(result)
        return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--operation", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--stage", action="append", default=[])
    parser.add_argument("--no-stage-apply", action="store_true",
                        help="finalize and persist the signed inventory without applying any bundle stage")
    parser.add_argument("--partial", action="store_true")
    parser.add_argument("--current-bundle", type=Path)
    parser.add_argument("--rollback-stage", action="append", default=[])
    parser.add_argument("--observe-only", action="store_true",
                        help="validate, server-side dry-run, and snapshot readiness without applying")
    parser.add_argument("--apply-only", action="store_true", help="Execute SSA; observe runtime health in a separate read-only step")
    args = parser.parse_args()
    if args.no_stage_apply and args.stage:
        parser.error("--no-stage-apply cannot be combined with --stage")
    if args.no_stage_apply and args.partial:
        parser.error("--no-stage-apply cannot be combined with --partial")
    contract = yaml.safe_load(args.contract.read_text())
    operation = json.loads(args.operation.read_text())
    selected_stages = set() if args.no_stage_apply else (set(args.stage) if args.stage else None)
    executor = Executor()
    executor.apply_only = args.apply_only
    result = executor.reconcile(contract, operation, args.bundle, args.state_dir,
                                  stages=selected_stages, finalize=not args.partial,
                                  current_bundle_path=args.current_bundle,
                                  rollback_stages=set(args.rollback_stage), observe_only=args.observe_only)
    print(json.dumps(result, sort_keys=True))
    return 1 if result.get("outcome") == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
