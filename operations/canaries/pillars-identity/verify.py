"""Read public CRD schemas from the specified kube context without submitting objects."""
from pathlib import Path
import json
import subprocess
import sys

import jsonschema
import yaml

HERE = Path(__file__).resolve().parent


def load(name):
    return yaml.safe_load((HERE / name).read_text())


def check(listener, cert, route):
    host = "db-rw.pilrs.org"
    namespace = "pillars-infra-identity"
    assert listener["hostname"] == host and listener["port"] == 443
    assert listener["protocol"] == "HTTPS" and listener["tls"]["mode"] == "Terminate"
    assert listener["allowedRoutes"]["namespaces"] == {
        "from": "Selector", "selector": {"matchLabels": {"kubernetes.io/metadata.name": namespace}}}
    assert cert["metadata"]["namespace"] == "kube-system"
    assert cert["spec"]["dnsNames"] == [host]
    assert cert["spec"]["issuerRef"] == {
        "group": "cert-manager.io", "kind": "ClusterIssuer", "name": "re8ch-service-dns01"}
    assert cert["spec"]["secretName"] == "pillars-identity-tls"
    assert listener["tls"]["certificateRefs"] == [
        {"group": "", "kind": "Secret", "name": cert["spec"]["secretName"]}]
    assert route["metadata"]["namespace"] == namespace and route["spec"]["hostnames"] == [host]
    assert route["spec"]["parentRefs"] == [{
        "group": "gateway.networking.k8s.io", "kind": "Gateway", "namespace": "kube-system",
        "name": "re8ch-gateway-canary", "sectionName": listener["name"]}]
    expected = {("GET", path) for path in ["authorize", "callback", "user", ".well-known/jwks.json"]}
    expected.update({("POST", "token"), ("POST", "logout")})
    for rule in route["spec"]["rules"]:
        match, = rule["matches"]
        path = match["path"]["value"].removeprefix("/auth/v1/")
        assert match["path"] == {"type": "Exact", "value": "/auth/v1/" + path}
        expected.remove((match["method"], path))
        assert rule["filters"] == [{"type": "URLRewrite", "urlRewrite": {
            "path": {"type": "ReplaceFullPath", "replaceFullPath": "/" + path}}}]
        assert rule["backendRefs"] == [{"group": "", "kind": "Service",
            "name": "pillars-identity-auth", "port": 9999, "weight": 1}]
    assert not expected


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable Python assertions")
    listener, cert, route = map(load, ["listener.fragment.yaml.in", "certificate.yaml.in", "auth-route.yaml.in"])
    check(listener, cert, route)
    if len(sys.argv) == 2:
        issuer = json.loads(subprocess.check_output(["kubectl", "--context", sys.argv[1],
                            "get", "clusterissuer", cert["spec"]["issuerRef"]["name"], "-o", "json"]))
        assert any(c["type"] == "Ready" and c["status"] == "True" for c in issuer["status"]["conditions"])
        solver, = issuer["spec"]["acme"]["solvers"]
        assert not solver.get("selector")
        assert solver["dns01"]["cnameStrategy"] == "Follow" and "cloudflare" in solver["dns01"]
        print("Issuer ready with DNS-01 CNAME following; domain delegation is unverified")
        for resource, obj in [("gateways.gateway.networking.k8s.io", listener),
                              ("certificates.cert-manager.io", cert),
                              ("httproutes.gateway.networking.k8s.io", route)]:
            crd = json.loads(subprocess.check_output(["kubectl", "--context", sys.argv[1],
                                                      "get", "crd", resource, "-o", "json"]))
            schema = next(v["schema"]["openAPIV3Schema"] for v in crd["spec"]["versions"] if v["name"] == "v1")
            if obj is listener:
                schema = schema["properties"]["spec"]["properties"]["listeners"]["items"]
            jsonschema.Draft4Validator(schema).validate(obj)
            print("Schema OK", resource)
    print("Six exact authentication routes checked")
