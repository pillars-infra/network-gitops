from pathlib import Path

import yaml


def test_atlantic_write_only_entry():
    source = Path(__file__).parents[1] / "customers/access/atlantic-otlp/receiver.yaml"
    config, deploy, service, route = yaml.safe_load_all(source.read_text())
    assert route["spec"]["hostnames"] == ["pillars.service.re8ch.com"]
    rule, = route["spec"]["rules"]
    path = "/ingest/atlantic/v1/logs"
    assert rule["matches"] == [{"path": {"type": "Exact", "value": path}}]
    assert rule["backendRefs"][0]["name"] == service["metadata"]["name"]
    pod = deploy["spec"]["template"]["spec"]
    assert not pod["automountServiceAccountToken"]
    assert all("@sha256:" in c["image"] for c in pod["containers"])
    proxy = config["data"]["haproxy.cfg"]
    assert path in proxy and "method POST" in proxy
    assert proxy.count("__ATLANTIC_AUTH_SHA256__") == 1
    assert proxy.index("sha2(256)") < proxy.index("del-header Authorization")
    collector = yaml.safe_load(config["data"]["collector.yaml"])
    assert list(collector["service"]["pipelines"]) == ["logs"]
    assert collector["receivers"]["otlp"]["protocols"]["http"]["endpoint"] == "127.0.0.1:4318"
    for processor in collector["processors"].values():
        assert {"action": "upsert", "key": "pillars.customer", "value": "atlantic"} in next(iter(processor.values()))
