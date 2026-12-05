#!/usr/bin/env python3
"""Customer-owned chart -> immutable plan -> bounded SSA, without RE8CH APIs.

RE8CH production continues through its protected Cloud SSA adapter. This entry
point refuses to adopt resources it does not own and never forces conflicts.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import yaml

from chart_inputs import fetch_chart, render_output
from unified_bundle import CLUSTER_SCOPED, assert_pinned_images, canonical

OWNER = "networking.re8ch.com/customer-installation"
BOOTSTRAP = {"CustomResourceDefinition", "Namespace", "ClusterRole", "ClusterRoleBinding", "Role", "RoleBinding"}
FORBIDDEN = {"Secret", "Node", "PersistentVolume", "PersistentVolumeClaim", "StorageClass",
             "MutatingWebhookConfiguration", "ValidatingWebhookConfiguration", "APIService"}
READY = {"Deployment", "DaemonSet", "StatefulSet"}


class InstallationError(ValueError):
    def __init__(self, message, diagnostic=""):
        super().__init__(message)
        self.diagnostic = diagnostic


class ResourceVersionConflict(InstallationError):
    pass


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def pinned_images(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "image" and isinstance(child, str) and not re.fullmatch(r"[^\s]+@sha256:[0-9a-f]{64}", child):
                raise InstallationError("chart contains an image without an immutable digest")
            pinned_images(child)
    elif isinstance(value, list):
        for child in value:
            pinned_images(child)


def normalize_quantities(value):
    """Kubernetes Quantity fields are strings, even if YAML parsed CPU as 1."""
    if isinstance(value, dict):
        resources = value.get("resources")
        if isinstance(resources, dict):
            for group in ("requests", "limits"):
                for name, quantity in (resources.get(group) or {}).items():
                    if isinstance(quantity, (int, float)) and not isinstance(quantity, bool):
                        resources[group][name] = str(quantity)
        for child in value.values():
            normalize_quantities(child)
    elif isinstance(value, list):
        for child in value:
            normalize_quantities(child)


def command(argv, data=None):
    result = subprocess.run(argv, input=data, capture_output=True, text=True, timeout=600)
    if result.returncode:
        # Helm and admission errors may contain values, endpoints or Secrets.
        if "the object has been modified" in result.stderr.lower():
            raise ResourceVersionConflict("resource changed during delivery", result.stderr)
        raise InstallationError("command failed; inspect the private diagnostic", result.stderr)
    return result.stdout


class Target:
    def __init__(self, kubeconfig, context, run=command):
        self.prefix = ["kubectl", "--kubeconfig", str(kubeconfig), "--context", context]
        self.run = run

    def call(self, *args, obj=None):
        return self.run(self.prefix + list(args), canonical(obj).decode() if obj else None)

    def identity(self):
        # The default Kubernetes Service is available even where kube-system
        # Namespace discovery is restricted. Bind the actual target, not a URL.
        obj = json.loads(self.call("get", "service", "kubernetes", "-n", "default", "-o", "json"))
        return obj["metadata"]["uid"]


def normalize(documents, namespace, installation):
    documents = copy.deepcopy(documents)
    normalize_quantities(documents)
    scopes = {o["spec"]["names"]["kind"]: o["spec"]["scope"]
              for o in documents if o.get("kind") == "CustomResourceDefinition"}
    identities = set()
    for obj in documents:
        if not isinstance(obj, dict) or not all(k in obj for k in ("apiVersion", "kind", "metadata")):
            raise InstallationError("chart contains a non-object document")
        kind, meta = obj["kind"], obj["metadata"]
        if not re.fullmatch(r"[A-Z][A-Za-z0-9]*", kind) or not re.fullmatch(r"[a-z0-9.-]+(?:/[a-z0-9]+)?", obj["apiVersion"]):
            raise InstallationError("invalid resource type")
        if kind in FORBIDDEN or kind.endswith("List") or obj.get("sops"):
            raise InstallationError("chart contains an unsupported protected object")
        if "helm.sh/hook" in (meta.get("annotations") or {}):
            raise InstallationError("Helm hooks need a separate reviewed lifecycle")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*", meta.get("name", "")) or meta.get("generateName") or any(k in meta for k in ("uid", "resourceVersion", "managedFields", "ownerReferences")):
            raise InstallationError("chart must contain named desired-state objects")
        if kind in CLUSTER_SCOPED or kind == "GatewayClass" or scopes.get(kind) == "Cluster":
            if meta.get("namespace"):
                raise InstallationError("cluster-scoped object has a namespace")
        else:
            if meta.get("namespace", namespace) != namespace:
                raise InstallationError("chart escapes the installation namespace")
            meta["namespace"] = namespace
        if kind == "Namespace" and meta["name"] != namespace:
            raise InstallationError("chart escapes the installation namespace")
        meta.setdefault("labels", {})
        if meta["labels"] is None:
            meta["labels"] = {}
        if meta["labels"].get(OWNER, installation) != installation:
            raise InstallationError("chart declares a different installation owner")
        meta["labels"][OWNER] = installation
        assert_pinned_images(obj)
        pinned_images(obj)
        identity = (obj["apiVersion"].split("/")[0] if "/" in obj["apiVersion"] else "core", kind, meta.get("namespace", ""), meta["name"])
        if identity in identities:
            raise InstallationError("duplicate resource identity")
        identities.add(identity)
    if not documents or len(documents) > 500:
        raise InstallationError("installation must contain 1 to 500 objects")
    return documents


def prepare(config_path, target, cache):
    spec = yaml.safe_load(config_path.read_text())
    if set(spec) != {"version", "installation", "namespace", "chart", "values"} or spec["version"] != 1:
        raise InstallationError("unsupported customer installation configuration")
    for field in ("installation", "namespace"):
        if not isinstance(spec[field], str) or len(spec[field]) > 63 or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", spec[field]):
            raise InstallationError("invalid installation or namespace name")
    if not isinstance(spec["values"], dict):
        raise InstallationError("values must be an object")
    version = json.loads(target.call("get", "--raw=/version"))["gitVersion"]
    cluster_uid = target.identity()
    chart = fetch_chart(spec["installation"], {"chart": spec["chart"]}, cache, config_path.parent.resolve())
    declaration = {"metadata": {"name": spec["installation"]}, "spec": {
        "targetNamespace": spec["namespace"], "values": spec["values"]}}
    rendered = render_output(declaration, chart, version, upgrade=False)
    docs = [o for o in yaml.safe_load_all(rendered) if o is not None]
    objects = normalize(docs, spec["namespace"], spec["installation"])
    # Do not publish this plan: rendered ConfigMaps may contain private topology.
    return {"version": 1, "installation": spec["installation"], "namespace": spec["namespace"],
            "clusterUID": cluster_uid, "kubernetesVersion": version,
            "chartSHA256": spec["chart"]["sha256"], "objects": objects}


def resource(obj):
    group = obj["apiVersion"].split("/")[0] if "/" in obj["apiVersion"] else ""
    return obj["kind"] + ("." + group if group else "")


def existing(target, obj, installation, expected_uid=None):
    meta = obj["metadata"]
    ns = ["-n", meta["namespace"]] if meta.get("namespace") else []
    output = target.call("get", resource(obj), meta["name"], *ns, "--ignore-not-found", "-o", "json")
    if not output.strip():
        if expected_uid is not None:
            raise InstallationError("owned resource disappeared during delivery")
        return None
    live = json.loads(output)
    if expected_uid is not None and live["metadata"]["uid"] != expected_uid:
        raise InstallationError("owned resource was replaced during delivery")
    if live["metadata"].get("labels", {}).get(OWNER) != installation:
        raise InstallationError("resource already belongs to another installation or writer")
    bound = copy.deepcopy(obj)
    # Prevent delete/recreate and concurrent updates between preflight and apply.
    bound["metadata"].update({k: live["metadata"][k] for k in ("uid", "resourceVersion")})
    return bound


def apply_owned(target, obj, installation, manager, uid):
    for attempt in range(3):
        try:
            bound = existing(target, obj, installation, uid)
            target.call("apply", "--server-side", "--field-manager", manager, "--dry-run=server", "-f", "-", obj=bound)
            # Native ownership migration and workload controllers may update
            # resourceVersion during preflight. Keep the original UID, refresh
            # only the version, and still reject every SSA field conflict.
            bound = existing(target, obj, installation, uid)
            target.call("apply", "--server-side", "--field-manager", manager, "-f", "-", obj=bound)
            return attempt
        except ResourceVersionConflict:
            if attempt == 2:
                raise


def deliver(plan, target, bootstrap=False):
    if plan.get("version") != 1 or target.identity() != plan["clusterUID"]:
        raise InstallationError("installation plan targets another cluster")
    objects = normalize(plan["objects"], plan["namespace"], plan["installation"])
    if objects != plan["objects"]:
        raise InstallationError("plan objects are not normalized")
    if any(o["kind"] in BOOTSTRAP or not o["metadata"].get("namespace") for o in objects) and not bootstrap:
        raise InstallationError("plan requires explicit --bootstrap authorization")
    manager = "network-customer/" + plan["installation"]
    version_retries = 0
    stages = [[o for o in objects if o["kind"] == "Namespace"],
              [o for o in objects if o["kind"] == "CustomResourceDefinition"],
              [o for o in objects if o["kind"] in BOOTSTRAP - {"Namespace", "CustomResourceDefinition"}],
              [o for o in objects if o["kind"] not in BOOTSTRAP]]
    for stage in stages:
        prepared = []
        for obj in stage:
            bound = existing(target, obj, plan["installation"])
            operation = ["apply", "--server-side"] if bound else ["create", "--save-config"]
            payload = bound or obj
            initial_manager = manager if bound else "kubectl-client-side-apply"
            target.call(*operation, "--field-manager", initial_manager, "--dry-run=server", "-f", "-", obj=payload)
            prepared.append((operation, payload, bound["metadata"]["uid"] if bound else None))
        for operation, payload, uid in prepared:
            if operation[0] == "create":
                # POST is create-only, so a racing foreign object rejects.
                # Native kubectl CSA->SSA migration then transfers our own
                # creation fields without force or manual managedFields edits.
                created = json.loads(target.call(*operation, "--field-manager", "kubectl-client-side-apply", "-f", "-", "-o", "json", obj=payload))
                uid = created["metadata"]["uid"]
            version_retries += apply_owned(target, payload, plan["installation"], manager, uid)
            if payload["kind"] == "CustomResourceDefinition":
                target.call("wait", "--for=condition=Established", "crd/" + payload["metadata"]["name"], "--timeout=120s")
    observed = 0
    for obj in objects:
        meta = obj["metadata"]
        ns = ["-n", meta["namespace"]] if meta.get("namespace") else []
        live = json.loads(target.call("get", resource(obj), meta["name"], *ns, "-o", "json"))
        if live["metadata"].get("labels", {}).get(OWNER) != plan["installation"]:
            raise InstallationError("installation ownership changed during readback")
        if obj["kind"] in READY:
            target.call("rollout", "status", resource(obj) + "/" + meta["name"], *ns, "--timeout=180s")
            observed += 1
    return {"version": 1, "delivery": "applied", "workloadRollouts": observed,
            "functionalVerification": "unverified", "prune": False, "resourceVersionRetries": version_retries}


def private_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(canonical(value))
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["prepare", "apply"])
    p.add_argument("--driver", choices=["ssa", "helm"], default="ssa")
    p.add_argument("--kubeconfig", required=True, type=Path)
    p.add_argument("--context", required=True)
    p.add_argument("--config", type=Path)
    p.add_argument("--plan", required=True, type=Path)
    p.add_argument("--digest")
    p.add_argument("--receipt", type=Path)
    p.add_argument("--bootstrap", action="store_true")
    args = p.parse_args()
    try:
        # Snapshot the explicitly selected connection privately. Never read the
        # user's ambient context or emit credentials to a plan/receipt/log.
        with tempfile.TemporaryDirectory(prefix="network-customer-") as td:
            snapshot = command(["kubectl", "--kubeconfig", str(args.kubeconfig), "--context", args.context,
                                "config", "view", "--minify", "--flatten", "--raw"])
            config = Path(td) / "connection.yaml"
            config.write_text(snapshot)
            config.chmod(0o600)
            target = Target(config, args.context)
            if args.driver == "helm":
                from customer_helm import execute, HelmRejected
                try:
                    execute(args, target, Path(td))
                except HelmRejected as error:
                    raise InstallationError(str(error)) from None
                return
            if args.action == "prepare":
                if args.config is None:
                    p.error("prepare requires --config")
                plan = prepare(args.config.resolve(), target, Path(td) / "charts")
                private_json(args.plan, plan)
                print(json.dumps({"planDigest": sha(args.plan.read_bytes()), "objects": len(plan["objects"])}))
            else:
                raw = args.plan.read_bytes()
                if args.digest != sha(raw):
                    raise InstallationError("apply requires the reviewed plan digest")
                if not args.receipt:
                    p.error("apply requires --receipt")
                receipt = {"version": 1, "planDigest": args.digest, "delivery": "failed-or-partial", "functionalVerification": "unverified"}
                private_json(args.receipt, receipt)
                receipt.update(deliver(json.loads(raw), target, args.bootstrap))
                private_json(args.receipt, receipt)
                print(json.dumps(receipt))
    except InstallationError as error:
        if error.diagnostic:
            private_json((args.receipt or args.plan).with_suffix(".diagnostic.json"), {"error": str(error), "details": error.diagnostic})
        p.exit(1, str(error) + "\n")
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        p.exit(1, "Installation stopped; details and rendered values remain private. Check configuration, target, ownership and permissions.\n")


if __name__ == "__main__":
    main()
