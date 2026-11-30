import sys
import hashlib
from pathlib import Path
from types import SimpleNamespace

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations" / "releases"))
import kube_endpoint


def test_main_endpoint_order_and_tls_identity():
    config = kube_endpoint.base_config("re8ch", "token", "ca")
    assert kube_endpoint.ENDPOINTS["re8ch"] == [
        "https://kube-api.service.re8ch.com:443",
        "https://179.255.126.104:443",
        "https://179.253.231.159:443",
        "https://223.159.210.222:6443",
    ]
    assert config["clusters"][0]["cluster"]["tls-server-name"] == "kube-api.service.re8ch.com"


def test_atlantic_mux_waits_for_fragmented_client_hello():
    manifest = (Path(__file__).resolve().parents[1] / "releases" / "networking-native-atlantic-among-clusters" / "resources.yaml").read_text()
    assert "tcp-request inspect-delay 5s" in manifest
    assert "tcp-request content accept if { req.ssl_hello_type 1 }" in manifest
    assert "reject unless { req.ssl_hello_type 1 }" not in manifest
    objects = list(yaml.safe_load_all(manifest))
    routes = next(obj for obj in objects if obj and obj.get("kind") == "ConfigMap" and obj["metadata"]["name"] == "among-clusters-edge-sni")
    gateway = next(obj for obj in objects if obj and obj.get("kind") == "Deployment" and obj["metadata"]["name"] == "among-clusters-gateway")
    checksum = hashlib.sha256(routes["data"]["haproxy.cfg"].encode()).hexdigest()
    assert gateway["spec"]["template"]["metadata"]["annotations"]["networking.re8ch.com/haproxy-config-sha256"] == checksum


def test_atlantic_stalwart_and_webmail_have_distinct_local_public_edge_backends():
    root = Path(__file__).resolve().parents[1]
    among_objects = list(yaml.safe_load_all((root / "releases/networking-native-atlantic-among-clusters/resources.yaml").read_text()))
    routes = next(obj for obj in among_objects if obj and obj.get("kind") == "ConfigMap" and obj["metadata"]["name"] == "among-clusters-edge-sni")
    assert "use_backend local_stalwart if { req.ssl_sni -i id.re8ch.com }" in routes["data"]["haproxy.cfg"]
    assert "use_backend local_webmail if { req.ssl_sni -i mail.re8ch.com }" in routes["data"]["haproxy.cfg"]
    assert "stalwart.mail-system.svc.cluster.local:443" in routes["data"]["haproxy.cfg"]
    assert "stalwart-webmail.mail-system.svc.cluster.local:443" in routes["data"]["haproxy.cfg"]
    policy = next(obj for obj in among_objects if obj and obj.get("kind") == "NetworkPolicy" and obj["metadata"]["name"] == "among-clusters-edge")
    mail_egress = next(rule for rule in policy["spec"]["egress"] if rule.get("to", [{}])[0].get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name") == "mail-system")
    assert {port["port"] for port in mail_egress["ports"]} == {443, 8443}
    hostnetwork_egress = next(rule for rule in policy["spec"]["egress"] if rule.get("to") == [{"ipBlock": {"cidr": "10.250.0.105/32"}}])
    assert hostnetwork_egress["ports"] == [{"protocol": "TCP", "port": 443}]

    mail_objects = list(yaml.safe_load_all((root / "releases/networking-native-atlantic-mail-system/resources.yaml").read_text()))
    assert not any(obj for obj in mail_objects if obj and obj.get("kind") == "Certificate")
    direct = next(obj for obj in mail_objects if obj and obj.get("kind") == "Service" and obj["metadata"]["name"] == "stalwart-direct-mail")
    assert direct["spec"]["externalIPs"] == ["2.28.106.230"]
    assert direct["spec"]["externalTrafficPolicy"] == "Local"
    deployment = next(obj for obj in mail_objects if obj and obj.get("kind") == "Deployment" and obj["metadata"]["name"] == "stalwart-webmail")
    containers = {item["name"]: item for item in deployment["spec"]["template"]["spec"]["containers"]}
    assert containers["tls-proxy"]["ports"] == [{"containerPort": 8443, "name": "https", "protocol": "TCP"}]
    webmail_service = next(obj for obj in mail_objects if obj and obj.get("kind") == "Service" and obj["metadata"]["name"] == "stalwart-webmail")
    assert {item["name"]: item["port"] for item in webmail_service["spec"]["ports"]} == {"http": 80, "https": 443}
    env = {item["name"]: item.get("value") for item in containers["webmail"]["env"]}
    assert env["OAUTH_CLIENT_ID"] == "705c1168-43d8-4ec3-980a-0327a59c7fc6"
    assert env["OAUTH_ISSUER_URL"] == "https://db-rw.re8ch.com/auth/v1"


def test_atlantic_mail_release_grant_bounds_stale_pod_recovery():
    root = Path(__file__).resolve().parents[1]
    objects = list(yaml.safe_load_all((root / "releases/networking-native-byoc-pilot/resources.yaml").read_text()))
    grant = next(obj for obj in objects if obj and obj.get("kind") == "ManagedAccessGrant" and obj["metadata"]["name"] == "re8ch-atlantic-networking-mail-system")
    rule = next(item for item in grant["spec"]["rules"] if item.get("resources") == ["pods"])
    assert rule == {
        "apiGroups": [""],
        "resourceNames": ["stalwart-flk-1"],
        "resources": ["pods"],
        "verbs": ["get", "patch", "update", "delete"],
    }

    atlantic_objects = list(yaml.safe_load_all((root / "releases/networking-native-atlantic-among-clusters/resources.yaml").read_text()))
    approval = next(obj for obj in atlantic_objects if obj and obj.get("kind") == "ConfigMap" and obj["metadata"]["name"] == "among-clusters-approval-re8ch-atlantic-networking-mail-system")
    assert approval["data"]["generation"] == "5"


def test_atlantic_webmail_captures_only_the_exact_stalwart_diagnostic():
    root = Path(__file__).resolve().parents[1]
    objects = list(yaml.safe_load_all((root / "releases/networking-native-atlantic-mail-system/resources.yaml").read_text()))
    deployment = next(obj for obj in objects if obj and obj.get("kind") == "Deployment" and obj["metadata"]["name"] == "stalwart-webmail")
    pod = deployment["spec"]["template"]["spec"]
    assert deployment["spec"]["template"]["metadata"]["annotations"] == {
        "incident.re8ch.com/stalwart-orphan-cleanup": "issue-382-container-state-diagnostic",
    }
    assert pod["hostPID"] is True
    cleanup = pod["initContainers"][0]
    assert cleanup["name"] == "capture-exact-stalwart-diagnostic"
    assert cleanup["securityContext"] == {
        "allowPrivilegeEscalation": True,
        "privileged": True,
        "runAsGroup": 0,
        "runAsNonRoot": False,
        "runAsUser": 0,
        "seccompProfile": {"type": "Unconfined"},
    }
    script = cleanup["args"][0]
    assert "kubepods-burstable-pod7691b6d5_6181_44f2_9edd_499f30f5bd2f" in script
    assert "expected='/usr/local/bin/stalwart --config /etc/stalwart/config.json'" in script
    assert "0::/system.slice/k3s-agent.service" in script
    assert "containerd-shim-runc-v2\\ -namespace\\ k8s.io\\ -id\\ *" in script
    assert 'inspect "$container"' in script and 'inspectp "$sandbox"' in script
    assert 'logs --tail=400 "$container"' in script
    assert 'ps -a -q --pod "$pod"' in script
    assert 'stalwart-flk-*|stalwart-idp-flk-*' in script
    assert "[redacted-email]" in script and "[redacted-token]" in script
    assert "rmp --force" not in script and "kill -" not in script
    mounts = {item["name"]: item for item in cleanup["volumeMounts"]}
    assert mounts == {
        "host-k3s-data": {"mountPath": "/var/lib/rancher/k3s/data", "name": "host-k3s-data", "readOnly": True},
        "host-k3s-runtime": {"mountPath": "/run/k3s/containerd", "name": "host-k3s-runtime"},
        "host-pod-logs": {"mountPath": "/var/log/pods", "name": "host-pod-logs", "readOnly": True},
    }
    volumes = {item["name"]: item for item in pod["volumes"]}
    assert volumes["host-k3s-data"]["hostPath"] == {"path": "/var/lib/rancher/k3s/data", "type": "Directory"}
    assert volumes["host-k3s-runtime"]["hostPath"] == {"path": "/run/k3s/containerd", "type": "Directory"}
    assert volumes["host-pod-logs"]["hostPath"] == {"path": "/var/log/pods", "type": "Directory"}


def test_atlantic_stalwart_public_ports_bypass_the_broken_nat_dataplane():
    root = Path(__file__).resolve().parents[1]
    objects = list(yaml.safe_load_all((root / "releases/networking-native-atlantic-mail-system/resources.yaml").read_text()))
    statefulset = next(obj for obj in objects if obj and obj.get("kind") == "StatefulSet" and obj["metadata"]["name"] == "stalwart-flk")
    pod = statefulset["spec"]["template"]["spec"]
    assert statefulset["spec"]["ordinals"] == {"start": 3}
    assert pod["nodeSelector"] == {"kubernetes.io/hostname": "overseas-flk"}
    assert pod["hostNetwork"] is True
    assert pod["hostPID"] is True
    assert pod["dnsPolicy"] == "ClusterFirstWithHostNet"
    assert statefulset["spec"]["replicas"] == 1
    ports = {port["name"]: port for port in pod["containers"][0]["ports"]}
    assert "https" not in ports
    assert statefulset["spec"]["template"]["metadata"]["annotations"][
        "incident.re8ch.com/https-listener-reload"
    ] == "issue-345-clean-replica"
    container = pod["containers"][0]
    mounts = {mount["name"]: mount["mountPath"] for mount in container["volumeMounts"]}
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    assert mounts["logs"] == "/var/log/stalwart"
    assert volumes["logs"]["emptyDir"] == {}
    assert [item["name"] for item in pod["initContainers"]] == [
        "remove-retired-stalwart-sandbox",
        "wait-for-migration",
    ]
    cleanup = pod["initContainers"][0]
    assert cleanup["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "capabilities": {"add": ["KILL"], "drop": ["ALL"]},
        "runAsGroup": 0,
        "runAsNonRoot": False,
        "runAsUser": 0,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    cleanup_script = cleanup["args"][0]
    assert "retired_cgroup=kubepods-burstable-pod7691b6d5_6181_44f2_9edd_499f30f5bd2f" in cleanup_script
    assert "expected='/usr/local/bin/stalwart --config /etc/stalwart/config.json'" in cleanup_script
    assert "0::/system.slice/k3s-agent.service" in cleanup_script
    assert "containerd-shim-runc-v2\\ -namespace\\ k8s.io\\ -id\\ *" in cleanup_script
    assert 'rmp --force "$sandbox"' in cleanup_script
    assert 'kill -TERM "$pid"' in cleanup_script
    assert 'kill -KILL "$pid"' in cleanup_script
    assert 'kill -TERM "$parent"' in cleanup_script
    assert 'kill -KILL "$parent"' in cleanup_script
    assert cleanup_script.count("grep -q \"$retired_cgroup\"") == 3
    assert cleanup_script.count("= \"$parent_actual\"") == 2
    assert "[ \"${#sandbox}\" -eq 64 ]" in cleanup_script
    cleanup_mounts = {mount["name"]: mount for mount in cleanup["volumeMounts"]}
    assert cleanup_mounts == {
        "host-k3s-data": {
            "mountPath": "/var/lib/rancher/k3s/data",
            "name": "host-k3s-data",
            "readOnly": True,
        },
        "host-k3s-runtime": {
            "mountPath": "/run/k3s/containerd",
            "name": "host-k3s-runtime",
        },
    }
    assert volumes["host-k3s-data"]["hostPath"] == {
        "path": "/var/lib/rancher/k3s/data",
        "type": "Directory",
    }
    assert volumes["host-k3s-runtime"]["hostPath"] == {
        "path": "/run/k3s/containerd",
        "type": "Directory",
    }
    assert not any(obj for obj in objects if obj and obj.get("kind") == "Pod")
    for name, number in {"smtp": 25, "smtps": 465, "submission": 587, "imaps": 993, "sieve": 4190}.items():
        assert ports[name]["containerPort"] == number
        assert "hostPort" not in ports[name]


def test_atlantic_mail_bootstrap_rbac_is_limited_to_the_stale_pod():
    root = Path(__file__).resolve().parents[1]
    objects = list(yaml.safe_load_all((root / "operations/releases/atlantic-platform-bootstrap-rbac.yaml").read_text()))
    role = next(obj for obj in objects if obj and obj.get("kind") == "Role" and obj["metadata"]["name"] == "github-cloud-ssa-atlantic-mail-system")
    pod_rules = [rule for rule in role["rules"] if rule["resources"] == ["pods"]]
    assert pod_rules == [{
        "apiGroups": [""],
        "resources": ["pods"],
        "resourceNames": ["stalwart-flk-1"],
        "verbs": ["get", "patch", "delete"],
    }]


def test_select_fails_over_and_persists_selected_endpoint(tmp_path, monkeypatch):
    attempts = []

    def run(argv, **kwargs):
        config = yaml.safe_load((tmp_path / "config").read_text())
        assert config["users"][0]["user"]["token"] == "token"
        endpoint = config["clusters"][0]["cluster"]["server"]
        attempts.append(endpoint)
        return SimpleNamespace(returncode=0 if endpoint.endswith("159:443") else 1, stderr="")

    monkeypatch.setattr(kube_endpoint.subprocess, "run", run)
    config = kube_endpoint.base_config("re8ch", "token", "ca")
    selected = kube_endpoint.select(tmp_path / "config", config, "re8ch")
    assert selected == "https://179.253.231.159:443"
    assert attempts == kube_endpoint.ENDPOINTS["re8ch"][:3]
    persisted = yaml.safe_load((tmp_path / "config").read_text())
    assert persisted["clusters"][0]["cluster"]["server"] == selected
    assert persisted["users"][0]["user"]["token"] == "token"


def test_select_treats_timeout_as_failover(tmp_path, monkeypatch):
    calls = 0

    def run(argv, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise kube_endpoint.subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(kube_endpoint.subprocess, "run", run)
    config = kube_endpoint.base_config("re8ch", "token", "ca")
    assert kube_endpoint.select(tmp_path / "config", config, "re8ch") == "https://179.255.126.104:443"


def test_select_reports_bounded_transport_failures(tmp_path, monkeypatch):
    monkeypatch.setattr(
        kube_endpoint.subprocess,
        "run",
        lambda argv, **kwargs: SimpleNamespace(returncode=1, stderr="certificate rejected " * 100),
    )
    config = kube_endpoint.base_config("re8ch-atlantic", "token", "ca")
    try:
        kube_endpoint.select(tmp_path / "config", config, "re8ch-atlantic")
    except Exception as error:
        message = str(error)
    assert "certificate rejected" in message
    assert len(message) < 400
