import datetime as dt
import hashlib
import http.client
import json
import threading
import types
from http.server import ThreadingHTTPServer
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "clusters/re8ch/advfab-public-api"
# The served code is the reviewed ConfigMap itself: test exactly what the pod mounts.
SOURCE = next(d for d in yaml.safe_load_all((DIR / "resources.yaml").read_text()) if d["kind"] == "ConfigMap")["data"]["server.py"]
api = types.ModuleType("advfab_public_api")
exec(compile(SOURCE, "server.py", "exec"), api.__dict__)
NOW = dt.datetime(2026, 12, 14, 13, 37, tzinfo=dt.timezone.utc)


def assessment(name, state, ready, observed="2026-12-14T13:35:25Z"):
    status = {"state": state, "observedAt": observed, "evidenceRefs": ["a", "b"],
              "pathEvidence": {"reachable": True, "address": "10.0.0.9"}}
    if ready is not None:
        status["nodeReady"] = ready
    return {"metadata": {"name": name, "uid": "u-1"}, "spec": {"peer": "192.168.1.1"}, "status": status}


def document():
    return api.project(
        [assessment("node-r640", "Ready", True), assessment("node-zan", "Stale", False, "2026-12-14T13:35:10.512+08:00"),
         assessment("tls-1e52a3", "Ready", None)],
        [{"metadata": {"name": "redundancy-churn"}, "status": {"state": "Open", "missingEvidence": ["a"] * 6}}],
        [{"status": {"state": "Complete"}}, {"status": {"state": "Incomplete"}}, {}], "re8ch-k3s", NOW)


def test_projection_publishes_only_fingerprints_states_counts_and_seconds():
    doc = document()
    text = json.dumps(doc)
    for private in ("node-r640", "node-zan", "tls-1e52a3", "10.0.0.9", "192.168", "u-1", "re8ch-k3s", "churn", ".512"):
        assert private not in text
    assert hashlib.sha256(b"advfab.org/public-v1\0node-r640").hexdigest()[:12] in {r["id"] for r in doc["pathAssessments"]}
    assert doc["source"]["cluster"] == "0c80f5a800ef"  # same fingerprint the site has published since 2026-10-12
    assert "2026-12-14T05:35:10Z" in {r["observedAt"] for r in doc["pathAssessments"]}
    assert doc["stateDistribution"]["observationEpisodes"] == {"Complete": 1, "Incomplete": 1, "unknown": 1}


def test_cache_bounds_api_load_and_keeps_last_good_view():
    calls, now = [], [0.0]

    def build():
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("apiserver 10.0.0.1 unreachable")
        return {"n": len(calls)}

    cache = api.Cache(build, 60, clock=lambda: now[0])
    assert cache.get() == b'{"n":1}'
    now[0] = 30; assert cache.get() == b'{"n":1}' and len(calls) == 1
    now[0] = 61; assert cache.get() == b'{"n":1}'  # failed refresh keeps last good view
    now[0] = 62; assert cache.get() == b'{"n":3}'
    assert api.Cache(lambda: 1 / 0, 60).get() is None


def serve(cache):
    server = ThreadingHTTPServer(("127.0.0.1", 0), api.handler(cache, {"https://advfab.org"}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def request(server, path, origin=None):
    conn = http.client.HTTPConnection(*server.server_address)
    conn.request("GET", path, headers={"Origin": origin} if origin else {})
    response = conn.getresponse()
    return response.status, dict(response.getheaders()), response.read()


def test_http_surface_is_one_cached_json_document_with_exact_cors():
    server = serve(api.Cache(document, 60))
    try:
        status, headers, body = request(server, "/v1/snapshot.json", "https://advfab.org")
        assert status == 200 and json.loads(body)["totals"]["pathAssessments"] == 3
        assert headers["Access-Control-Allow-Origin"] == "https://advfab.org"
        assert headers["Cache-Control"] == "public, max-age=60" and headers["X-Content-Type-Options"] == "nosniff"
        assert "Access-Control-Allow-Origin" not in request(server, "/v1/snapshot.json", "https://evil.example")[1]
        assert request(server, "/apis/networking.advfab.org/v1alpha1/networkpathassessments")[0] == 404
        assert "Python" not in request(server, "/v1/snapshot.json")[1]["Server"]
    finally:
        server.shutdown()
    broken = serve(api.Cache(lambda: 1 / 0, 60))
    try:
        status, _, body = request(broken, "/v1/snapshot.json")
        assert status == 503 and b"Zero" not in body
    finally:
        broken.shutdown()


def test_manifests_are_list_only_pinned_hardened_and_routed_to_one_path():
    docs = {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all((DIR / "resources.yaml").read_text()) if d}
    assert docs[("ClusterRole", "advfab-public-api")]["rules"] == [{
        "apiGroups": ["networking.advfab.org"],
        "resources": ["networkpathassessments", "tradeofftriangles", "networkobservationepisodes"], "verbs": ["list"]}]
    pod = docs[("Deployment", "advfab-public-api")]["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert "@sha256:" in container["image"] and pod["securityContext"]["runAsNonRoot"]
    assert container["securityContext"]["readOnlyRootFilesystem"] and container["securityContext"]["capabilities"]["drop"] == ["ALL"]
    route = docs[("HTTPRoute", "advfab-public-api")]["spec"]
    assert route["hostnames"] == ["advfab.service.re8ch.com", "api.advfab.org"]
    assert {r["sectionName"] for r in route["parentRefs"]} == {"service-wildcard-https", "api-advfab-https"}
    dns = docs[("Ingress", "advfab-public-api-dns")]
    assert dns["spec"]["ingressClassName"] == "external-dns-only"
    assert dns["metadata"]["labels"] == {"networking.advfab.org/dns-authority": "public-edge"}
    assert dns["metadata"]["annotations"]["external-dns.alpha.kubernetes.io/hostname"] == "api.advfab.org"
    assert route["rules"][0]["matches"] == [{"path": {"type": "Exact", "value": "/v1/snapshot.json"}}]
    assert "advfab-public-api" in yaml.safe_load((ROOT / "clusters/re8ch/kustomization.yaml").read_text())["resources"]
