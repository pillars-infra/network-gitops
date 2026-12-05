"""Native Helm lifecycle for customer-owned charts with CRDs and test hooks."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re

import yaml

from chart_inputs import fetch_chart, render_output
from unified_bundle import CLUSTER_SCOPED, canonical


class HelmRejected(ValueError):
    pass


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def helm(target, *argv):
    return target.run(["helm", *argv, "--kubeconfig", target.prefix[2], "--kube-context", target.prefix[4]])


def release(target, name, namespace):
    rows = json.loads(helm(target, "list", "--filter", "^" + re.escape(name) + "$", "-n", namespace, "-o", "json"))
    if not rows:
        return None
    state = json.loads(helm(target, "status", name, "-n", namespace, "-o", "json"))
    if state["info"]["status"].startswith("pending-") or state["info"]["status"] == "uninstalling":
        raise HelmRejected("another Helm lifecycle operation is active")
    return {"revision": int(state["version"]), "status": state["info"]["status"],
            "description": state["info"].get("description", "")}


def prepare(config_path, target, temporary):
    from customer_install import pinned_images
    spec = yaml.safe_load(config_path.read_text())
    required = {"version", "installation", "namespace", "chart", "values"}
    if set(spec) - (required | {"allowedNamespaces"}) or not required <= set(spec) or spec["version"] != 1:
        raise HelmRejected("invalid Helm installation configuration")
    for name in (spec["installation"], spec["namespace"]):
        if not isinstance(name, str) or len(name) > 53 or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", name):
            raise HelmRejected("invalid Helm installation name")
    allowed = spec.get("allowedNamespaces", [spec["namespace"]])
    if not isinstance(allowed, list) or spec["namespace"] not in allowed or any(
            not isinstance(n, str) or len(n) > 63 or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", n) for n in allowed):
        raise HelmRejected("invalid Helm namespace boundary")
    if not isinstance(spec["values"], dict):
        raise HelmRejected("Helm values must be an object")
    uid = target.identity()
    version = json.loads(target.call("get", "--raw=/version"))["gitVersion"]
    current = release(target, spec["installation"], spec["namespace"])
    chart = fetch_chart(spec["installation"], {"chart": spec["chart"]}, temporary / "charts", config_path.parent.resolve())
    rendered = render_output({"metadata": {"name": spec["installation"]}, "spec": {
        "targetNamespace": spec["namespace"], "values": spec["values"]}}, chart, version, upgrade=current is not None)
    objects = [obj for obj in yaml.safe_load_all(rendered) if obj]
    if not objects or len(objects) > 500:
        raise HelmRejected("Helm chart must contain 1 to 500 objects")
    scopes = {(obj["spec"]["group"], obj["spec"]["names"]["kind"]): obj["spec"]["scope"]
              for obj in objects if obj.get("kind") == "CustomResourceDefinition"}
    bootstrap = False
    inventory = []
    discovered_scopes = {}
    for obj in objects:
        meta, kind = obj["metadata"], obj["kind"]
        if kind == "Secret":
            raise HelmRejected("use existing Secret references; chart Secret payloads are not plan inputs")
        pinned_images(obj)
        group = obj["apiVersion"].split("/")[0] if "/" in obj["apiVersion"] else ""
        cluster = kind in CLUSTER_SCOPED or kind == "GatewayClass" or scopes.get((group, kind)) == "Cluster"
        if group not in {"", "apps", "batch", "rbac.authorization.k8s.io", "policy", "networking.k8s.io", "autoscaling"} and not cluster and (group, kind) not in scopes:
            api_version = obj["apiVersion"]
            if api_version not in discovered_scopes:
                api = json.loads(target.call("get", "--raw=/apis/" + api_version))
                discovered_scopes[api_version] = {r["kind"]: r["namespaced"] for r in api["resources"] if "/" not in r["name"]}
            if kind not in discovered_scopes[api_version]:
                raise HelmRejected("resource scope is absent from the target API")
            cluster = not discovered_scopes[api_version][kind]
        ns = "" if cluster else meta.get("namespace", spec["namespace"])
        if ns and ns not in allowed:
            raise HelmRejected("Helm chart escapes its declared namespace boundary")
        if kind == "Namespace" and meta["name"] not in allowed:
            raise HelmRejected("Helm chart creates an undeclared namespace")
        bootstrap |= cluster or kind in {"Role", "RoleBinding"}
        inventory.append({"apiVersion": obj["apiVersion"], "kind": kind, "namespace": ns,
                          "name": meta["name"], "hook": meta.get("annotations", {}).get("helm.sh/hook", "")})
    namespace_exists = target.call("get", "namespace", spec["namespace"], "--ignore-not-found", "-o", "name").strip()
    return {"version": 1, "driver": "helm", "installation": spec["installation"], "namespace": spec["namespace"],
            "allowedNamespaces": allowed, "clusterUID": uid, "kubernetesVersion": version,
            "helmVersion": target.run(["helm", "version", "--short"]).strip(),
            "chartSHA256": spec["chart"]["sha256"], "chartArchive": base64.b64encode(chart.read_bytes()).decode(),
            "values": spec["values"], "expectedRelease": current, "bootstrapRequired": bool(bootstrap or not namespace_exists),
            "inventory": inventory, "renderedDigest": digest(rendered)}, rendered


def apply(plan, plan_digest, target, temporary, bootstrap=False):
    if plan.get("version") != 1 or plan.get("driver") != "helm" or target.identity() != plan["clusterUID"]:
        raise HelmRejected("Helm plan targets another cluster")
    if target.run(["helm", "version", "--short"]).strip() != plan["helmVersion"]:
        raise HelmRejected("Helm version differs from the reviewed compiler")
    archive = base64.b64decode(plan["chartArchive"], validate=True)
    if hashlib.sha256(archive).hexdigest() != plan["chartSHA256"]:
        raise HelmRejected("Helm archive differs from the reviewed digest")
    if plan["bootstrapRequired"] and not bootstrap:
        raise HelmRejected("Helm plan requires explicit bootstrap authorization")
    chart = temporary / "accepted-chart.tgz"
    chart.write_bytes(archive)
    values = temporary / "accepted-values.yaml"
    values.write_text(yaml.safe_dump(plan["values"]))
    values.chmod(0o600)
    name, namespace = plan["installation"], plan["namespace"]
    current = release(target, name, namespace)
    marker = "network-customer:" + plan_digest
    replay = bool(current and current["status"] == "deployed" and current["description"] == marker)
    if not replay:
        if current != plan["expectedRelease"]:
            raise HelmRejected("Helm release changed after preparation")
        operation = "upgrade" if current else "install"
        common = [name, str(chart), "-n", namespace, "--values", str(values), "--description", marker,
                  "--wait=legacy", "--wait-for-jobs", "--timeout", "8m"]
        if operation == "install":
            common.append("--create-namespace")
        # Helm owns CRD ordering, release history and hook semantics. Never add
        # take-ownership, force, insecure TLS or a platform credential exchange.
        # Helm connects to the API for rendering/ownership checks here; this
        # is not a per-object Kubernetes admission dry-run or a transaction.
        helm(target, operation, *common, "--dry-run=server", "--hide-secret")
        helm(target, operation, *common)
        current = release(target, name, namespace)
    if not current or current["status"] != "deployed" or current["description"] != marker:
        raise HelmRejected("Helm release readback did not confirm the accepted plan")
    if target.identity() != plan["clusterUID"]:
        raise HelmRejected("Helm target identity changed during delivery")
    workloads = 0
    for obj in plan["inventory"]:
        if obj["kind"] not in {"DaemonSet", "Deployment", "StatefulSet"} or obj.get("hook"):
            continue
        target.call("rollout", "status", obj["kind"] + "/" + obj["name"], "-n", obj["namespace"], "--timeout=180s")
        if obj["kind"] == "DaemonSet":
            live = json.loads(target.call("get", "daemonset", obj["name"], "-n", obj["namespace"], "-o", "json"))
            desired = live["status"].get("desiredNumberScheduled", 0)
            if desired < 1 or live["status"].get("numberReady", 0) != desired:
                raise HelmRejected("Helm DaemonSet has no complete ready placement")
        workloads += 1
    return {"version": 1, "driver": "helm", "delivery": "accepted-replay" if replay else "applied",
            "releaseRevision": current["revision"], "releaseStatus": current["status"],
            "workloadsObserved": workloads, "functionalVerification": "unverified", "planDigest": plan_digest}


def execute(args, target, temporary):
    from customer_install import private_json
    if args.action == "prepare":
        if not args.config:
            raise HelmRejected("Helm preparation requires a configuration")
        plan, rendered = prepare(args.config.resolve(), target, temporary)
        private_json(args.plan, plan)
        rendered_path = args.plan.with_suffix(".rendered.yaml")
        descriptor = os.open(rendered_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(rendered)
        print(json.dumps({"driver": "helm", "planDigest": digest(args.plan.read_bytes()),
                          "objects": len(plan["inventory"]), "bootstrapRequired": plan["bootstrapRequired"]}))
    else:
        if not args.receipt:
            raise HelmRejected("Helm application requires a private receipt path")
        raw = args.plan.read_bytes()
        if args.digest != digest(raw):
            raise HelmRejected("Helm application requires the reviewed plan digest")
        private_json(args.receipt, {"driver": "helm", "delivery": "failed-or-partial", "planDigest": args.digest})
        result = apply(json.loads(raw), args.digest, target, temporary, args.bootstrap)
        private_json(args.receipt, result)
        print(json.dumps(result))
