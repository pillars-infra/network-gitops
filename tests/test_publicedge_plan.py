from datetime import datetime, timezone
from pathlib import Path
from runpy import run_path

import pytest

plan = run_path(str(Path(__file__).parents[1] / "operations/customers/plan_publicedge.py"))["plan"]
now = datetime(2026, 1, 1, tzinfo=timezone.utc)
prefix = "networking.re8ch.com/"


@pytest.fixture
def fixture():
    identity = dict(name="demo", namespace="sample", uid="service-id", resourceVersion="9")
    service = dict(apiVersion="v1", kind="Service", metadata=dict(identity, annotations={prefix+"visibility": "public"}),
                   spec=dict(selector={"app": "demo"}, ports=[dict(port=8080, name="web", appProtocol="http")]))
    binding = dict(service=identity, port=8080, appProtocol="http", domain="Demo.example.org.",
                   backend="demo-backend", target=dict(uid="edge", revision="1"), probePaths=["/healthz"],
                   expiresAt="2027-01-01T00:00:00Z")
    binding["class"] = "standard"
    return service, binding


def test_opt_in(fixture):
    svc, auth = fixture
    request = plan(svc, auth, now)
    assert request == dict(action="service.register", target=auth["target"], parameters=dict(
        domain="demo.example.org", definition={"service":"demo-backend", "class":"standard",
                                               "probePath":"/healthz", "acceptedStatuses":[200]}))
    svc["metadata"].pop("annotations")
    assert plan(svc, {}, now) is None


def test_multiple(fixture):
    svc, auth = fixture
    svc["spec"]["ports"].append(dict(name="metrics", port=9090, appProtocol="http"))
    with pytest.raises(ValueError):
        plan(svc, auth, now)
    svc["metadata"]["annotations"][prefix+"public-port"] = "web"
    assert plan(svc, auth, now)["action"] == "service.register"


@pytest.mark.parametrize("change", [
    lambda s,b: b.update(expiresAt="2025-01-01T00:00:00Z"),
    lambda s,b: b.update(domain="*.example.org"),
    lambda s,b: b.update(port=8081),
    lambda s,b: s["metadata"].update(resourceVersion="10"),
    lambda s,b: s["metadata"].update(namespace="other"),
    lambda s,b: s["metadata"]["annotations"].update({prefix+"probe-path":"/admin"}),
    lambda s,b: s["spec"].update(type="ExternalName"),
    lambda s,b: s["spec"]["ports"][0].update(protocol="UDP"),
])
def test_reject(fixture, change):
    change(*fixture)
    with pytest.raises(ValueError):
        plan(*fixture, now)
