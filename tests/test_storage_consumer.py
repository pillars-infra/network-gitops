"""Optional cross-repository conformance test. Set STRATA_STORAGECTL to a reviewed storagectl.py."""
from datetime import datetime, timezone
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
from runpy import run_path
import subprocess
import sys
from threading import Thread

import pytest

plan = run_path(str(Path(__file__).parents[1] / "operations/customers/plan_publicedge.py"))["plan"]


class Consumer(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/healthz":
            status, content = 200, b"ready"
        elif self.path == "/fixture" and self.server.allow_read:
            status, content = 200, b"verified content"
        else:
            status, content = 403, b"denied"
        self.send_response(status)
        self.end_headers()
        self.wfile.write(content)


def read(address, host, path):
    connection = HTTPConnection(*address, timeout=2)
    try:
        connection.request("GET", path, headers={"Host": host})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def publication(port):
    identity = dict(name="consumer", namespace="demo", uid="consumer-id", resourceVersion="1")
    service = dict(apiVersion="v1", kind="Service",
                   metadata=dict(identity, annotations={"networking.re8ch.com/visibility": "public"}),
                   spec=dict(selector={"app": "consumer"}, ports=[dict(port=port, appProtocol="http")]))
    binding = dict(service=identity, port=port, appProtocol="http", domain="consumer.example.test",
                   backend="consumer", target=dict(uid="edge", revision="1"), probePaths=["/healthz"],
                   expiresAt="2027-01-01T00:00:00Z")
    binding["class"] = "standard"
    return plan(service, binding, datetime(2026, 1, 1, tzinfo=timezone.utc))["parameters"]


def compare_snapshot(tmp_path, active):
    scope = dict(tenant="demo", principal="reader", provider="aws", providerAccount="123456789012",
                 resource="arn:aws:s3:::demo-bucket/fixture", epoch=3)
    service = dict(serviceRef="demo/consumer", requires=[dict(name="data", protocol="s3")],
                   attachments=dict(data=dict(scope, operation="s3:GetObject")))
    grant = dict(scope, active=active, operations=["s3:GetObject"])
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(dict(serviceRef=service["serviceRef"], grants=dict(data=grant))))
    run = subprocess.run([sys.executable, os.environ["STRATA_STORAGECTL"], "plan", "--attach-only", path],
                         input=json.dumps(service), text=True, capture_output=True, timeout=10)
    if not active:
        assert run.returncode == 2 and "delegation" in run.stderr and not run.stdout
        return
    assert run.returncode == 0, run.stderr
    match = json.loads(run.stdout)
    assert match["activated"] is False
    assert match["matches"] == [dict(name="data", **service["attachments"]["data"])]


@pytest.mark.skipif(not os.getenv("STRATA_STORAGECTL"), reason="requires the Strata #225 CLI")
@pytest.mark.parametrize("active,online,allow_read", [
    (True, False, False), (False, True, False), (True, True, False), (True, True, True)
])
def test_publication_is_independent_of_resource_access(tmp_path, active, online, allow_read):
    compare_snapshot(tmp_path, active)
    with HTTPServer(("127.0.0.1", 0), Consumer, bind_and_activate=False) as server:
        server.server_bind()
        address = server.server_address
        params = publication(address[1])
        host, definition = params["domain"], params["definition"]
        assert set(definition) == {"service", "class", "probePath", "acceptedStatuses"}
        if not online:
            with pytest.raises((ConnectionRefusedError, TimeoutError)):
                read(address, host, definition["probePath"])
            return
        server.allow_read = allow_read
        server.server_activate()
        worker = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            assert read(address, host, definition["probePath"])[0] in definition["acceptedStatuses"]
            expected = (200, b"verified content") if allow_read else (403, b"denied")
            assert read(address, host, "/fixture") == expected
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.parametrize("online,allow_read,rbac,rpc,verdict", [
    (True, True, "allowed", "ok", "success"),
    (True, False, "allowed", "denied", "denied"),
    (False, False, "allowed", "transport_failed", "transport_failed"),
    (False, False, "denied", "transport_failed", "denied"),
])
def test_consumer_receipt_keeps_rpc_separate_from_grant(online, allow_read, rbac, rpc, verdict):
    """Reuse the loopback consumer and planner. RBAC remains a synthetic input."""
    from operations.customers.consumer_path import reduce_path

    with HTTPServer(("127.0.0.1", 0), Consumer, bind_and_activate=False) as server:
        server.server_bind()
        address = server.server_address
        params = publication(address[1])
        expected = dict(subject="demo/reader", targetUid="edge", targetRevision="1",
                        domain=params["domain"], route="/fixture", session="fixture-session",
                        method="GET", requestId="fixture-request")
        if online:
            server.allow_read = allow_read
            server.server_activate()
            worker = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            worker.start()
            try:
                assert read(address, params["domain"], params["definition"]["probePath"])[0] == 200
                status, content = read(address, params["domain"], expected["route"])
                if status == 200:
                    assert content == b"verified content"
                    observed = "ok"
                elif status == 403:
                    assert content == b"denied"
                    observed = "denied"
                else:
                    pytest.fail("unexpected loopback consumer response")
            finally:
                server.shutdown()
                worker.join()
        else:
            with pytest.raises((ConnectionRefusedError, TimeoutError)):
                read(address, params["domain"], expected["route"])
            observed = "transport_failed"
        assert observed == rpc
        receipts = [
            dict(path=expected.copy(), stage="rbac", receipt="auth-1", result=rbac),
            dict(path=expected.copy(), stage="consumer_rpc", receipt="read-1", result=observed),
        ]
        assert reduce_path(expected, receipts, set()) == dict(
            verdict=verdict, rbac=rbac, consumer_rpc=rpc)
