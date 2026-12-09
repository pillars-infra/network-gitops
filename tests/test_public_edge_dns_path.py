from pathlib import Path
import socket

import yaml

ROOT = Path(__file__).resolve().parents[1]


def router(monkeypatch):
    docs = yaml.safe_load_all((ROOT / 'clusters/re8ch/resources.yaml').read_text())
    cm = next(o for o in docs if o and o.get('kind') == 'ConfigMap'
              and o['metadata']['name'] == 'powerdns-cloud-authorities')
    monkeypatch.setenv('LISTEN_ADDRESS', '192.0.2.10')
    monkeypatch.setenv('PUBLIC_EDGE_MANAGER_DNS_SERVICE_HOST', '127.0.0.1')
    ns = {'__name__': 'test_router'}
    exec(compile(cm['data']['dns-router.py'], 'dns-router.py', 'exec'), ns)
    return ns


def test_provider_and_overlay_receive_both_dns_transports(monkeypatch):
    ns = router(monkeypatch)
    calls = []
    class Listener:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def connect(self, target): pass
        def getsockname(self): return ('198.51.100.10', 10000)
        def setsockopt(self, *args): pass
        def bind(self, target): calls.append(target)
        def listen(self, *args): pass
        def close(self): pass
    monkeypatch.setattr(socket, 'socket', lambda *args: Listener())
    addresses = ns['listener_addresses']()
    assert addresses == ['192.0.2.10', '198.51.100.10']
    assert len(ns['bind_listeners'](addresses)) == 4
    assert calls == [(address, 53) for address in addresses for _ in range(2)]


def test_service_targets_backend_not_frontend_listener():
    docs = list(yaml.safe_load_all((ROOT / 'releases/networking-helm-public-edge-manager-regional-routing/resources.yaml').read_text()))
    ds = next(o for o in docs if o['kind'] == 'DaemonSet' and o['metadata']['name'] == 'public-edge-manager')
    env = {e['name']: e for e in ds['spec']['template']['spec']['containers'][0]['env']}
    assert env['DNS_PORT']['value'] == '1053'
    assert env['BIND_ADDRESS']['valueFrom']['fieldRef']['fieldPath'] == 'status.hostIP'
    svc = next(o for o in docs if o['kind'] == 'Service' and o['metadata']['name'] == 'public-edge-manager-dns')
    assert {(p['protocol'], p['port'], p['targetPort']) for p in svc['spec']['ports']} == {
        ('UDP', 53, 1053), ('TCP', 53, 1053)}


def test_public_queries_do_not_fall_back_to_legacy_axfr_data(monkeypatch):
    ns = router(monkeypatch)
    # No query name or record type may send clients back to the stale BIND zone.
    ns['classify'] = lambda source: '198.18.2.1'
    seen = []
    ns['set_ecs'] = lambda packet, address, replace=False: seen.append((address, replace)) or packet
    for packet in (b'api-query', b'NS-query', b'SOA-query', b'AAAA-query'):
        forwarded, target = ns['routed'](packet, '192.0.2.20')
        assert forwarded == packet
        assert target == ns['EDGE']
        assert target != ns['BIND']
    assert seen == [('198.18.2.1', True)] * 4


def test_local_first_keeps_geo_ecs_and_each_transport(monkeypatch):
    import struct
    ns = router(monkeypatch)
    query = struct.pack('!HHHHHH', 42, 0x0100, 1, 0, 0, 0)
    reply = struct.pack('!HHHHHH', 42, 0x8400, 1, 0, 1, 0)
    classified, targets = [], []
    ns['classify'] = lambda source: classified.append(source) or '198.18.2.1'
    ns['set_ecs'] = lambda packet, address, replace=False: packet
    ns['exchange'] = lambda packet, target, tcp: targets.append((target, tcp)) or reply
    for tcp in (False, True):
        assert ns['forward_query'](query, '192.0.2.20', tcp) == reply
    assert targets == [(ns['LOCAL_EDGE'], False), (ns['LOCAL_EDGE'], True)]
    assert classified == ['192.0.2.20', '192.0.2.20']


def test_local_failure_or_invalid_dns_uses_service_without_sticky_selection(monkeypatch):
    import struct
    ns = router(monkeypatch)
    query = struct.pack('!HHHHHH', 42, 0x0100, 1, 0, 0, 0)
    reply = struct.pack('!HHHHHH', 42, 0x8400, 1, 0, 1, 0)
    ns['routed'] = lambda packet, source: (packet, ns['EDGE'])
    for failure in (OSError('backend unreachable'), TimeoutError('read timeout'),
                    struct.pack('!HHHHHH', 42, 0x8002, 1, 0, 0, 0),
                    struct.pack('!HHHHHH', 99, 0x8400, 1, 0, 0, 0)):
        for tcp in (False, True):
            calls = []
            def exchange(packet, target, transport):
                calls.append((target, transport))
                if target == ns['LOCAL_EDGE']:
                    if isinstance(failure, Exception): raise failure
                    return failure
                return reply
            ns['exchange'] = exchange
            assert ns['forward_query'](query, '192.0.2.20', tcp) == reply
            assert calls == [(ns['LOCAL_EDGE'], tcp), (ns['EDGE'], tcp)]
    # Local recovery is used on the next request; a failed local read isn't sticky.
    calls = []
    ns['exchange'] = lambda packet, target, tcp: calls.append(target) or reply
    assert ns['forward_query'](query, '192.0.2.20', False) == reply
    assert calls == [ns['LOCAL_EDGE']]


def test_all_backends_down_does_not_serve_stale_zone_or_false_success(monkeypatch):
    import pytest
    import struct
    ns = router(monkeypatch)
    ns['routed'] = lambda packet, source: (packet, ns['EDGE'])
    query = struct.pack('!HHHHHH', 42, 0x0100, 1, 0, 0, 0)
    calls = []
    def exchange(packet, target, tcp):
        calls.append(target)
        raise OSError('down')
    ns['exchange'] = exchange
    for tcp in (False, True):
        with pytest.raises(OSError, match='no authoritative'):
            ns['forward_query'](query, '192.0.2.20', tcp)
    assert calls == [ns['LOCAL_EDGE'], ns['EDGE']] * 2
    assert ns['BIND'] not in calls
