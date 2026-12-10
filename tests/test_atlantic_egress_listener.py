"""Follow the actual Mihomo Service hop to the Gateway listener, not its name."""
import json
from pathlib import Path
import yaml

ROOT = Path(__file__).parents[1]


def objects(path):
    return [o for o in yaml.safe_load_all((ROOT / path).read_text()) if o]


def test_atlantic_socks_bridge_cannot_reenter_colocated_cn_exit():
    cohort = objects('releases/networking-helm-among-clusters-agent-among-clusters/resources.yaml')
    gateway = next(o for o in cohort if o['kind'] == 'Deployment' and o['metadata']['name'] == 'among-clusters-gateway')
    container, = gateway['spec']['template']['spec']['containers']
    imports = json.loads(next(e['value'] for e in container['env'] if e['name'] == 'IMPORTS_JSON'))
    route, = [r for r in imports if r['name'] == 'atl-exit']
    listener_port = int(route['listen'].rsplit(':', 1)[1])
    configs = objects('releases/networking-native-mihomo-routing/resources.yaml')
    cm = next(o for o in configs if o['kind'] == 'ConfigMap')
    cn = yaml.safe_load(cm['data']['cn.yaml'])
    cn_exit = yaml.safe_load(cm['data']['exit.yaml'])
    atlantic, = [p for p in cn['proxies'] if p['name'] == 'ATLANTIC']
    assert listener_port != cn_exit['mixed-port'], 'Gateway import must not alias the host-network CN SOCKS socket'
    service = next(o for o in cohort if o['kind'] == 'Service')
    port, = [p for p in service['spec']['ports'] if p['name'] == 'atl-exit']
    assert port['port'] == 1080
    assert atlantic['type'] == 'anytls'
    assert atlantic['server'] == atlantic['sni'] == 'direct-la.access.re8ch.com'
    assert atlantic['port'] == 443
    assert atlantic['skip-cert-verify'] is False
    assert atlantic['password'] == '__ATLANTIC_PASSWORD__'
    assert port['targetPort'] == listener_port
    declared, = [p for p in container['ports'] if p['name'] == 'atl-exit']
    assert declared['containerPort'] == listener_port
    assert route['sessionOnly'] is True
    assert route['expectedSPIFFEID'] == 'spiffe://atlantic.re8ch.com/cluster/re8ch-atlantic'
    policy = next(o for o in cohort if o['kind'] == 'NetworkPolicy' and o['metadata']['name'] == 'among-clusters-gateway')
    assert any({'protocol': 'TCP', 'port': listener_port} in r.get('ports', [])
               and {'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'egress-fabric'}}} in r.get('from', [])
               for r in policy['spec']['ingress']), 'Ingress must permit the actual bridge listener rather than the frontend port'
    source = objects('clusters/re8ch/resources.yaml')
    agent = next(o for o in source if o['kind'] == 'HelmRelease' and o['metadata']['name'] == 'among-clusters-agent')
    assert listener_port not in agent['spec']['values']['gateway']['publicAuthority']['requiredForwardPorts']


def test_atlantic_quic_prefers_la_public_mesh_relays_with_r640_fallback():
    provider = objects('releases/networking-helm-among-clusters-agent-among-clusters/resources.yaml')
    service = next(o for o in provider if o['kind'] == 'Service' and o['metadata']['name'] == 'among-clusters-gateway')
    gateway_port = next(p for p in service['spec']['ports'] if p['name'] == 'gateway')
    assert service['spec']['type'] == 'NodePort'
    assert gateway_port == {'name': 'gateway', 'nodePort': 30443, 'port': 8443,
                            'protocol': 'UDP', 'targetPort': 8443}

    atlantic = objects('releases/networking-native-atlantic-among-clusters/resources.yaml')
    gateway = next(o for o in atlantic if o['kind'] == 'Deployment' and o['metadata']['name'] == 'among-clusters-gateway')
    env = {item['name']: item.get('value') for item in gateway['spec']['template']['spec']['containers'][0]['env']}
    sessions = json.loads(env['PEER_SESSIONS_JSON'])
    assert sessions == [{
        'endpoints': ['10.250.0.104:30443', '10.250.0.220:30443', '223.159.210.222:8443'],
        'expectedSPIFFEID': 'spiffe://re8ch.internal/cluster/re8ch',
    }]

    gateway_policy = next(o for o in atlantic if o['kind'] == 'NetworkPolicy'
                          and o['metadata']['name'] == 'among-clusters-gateway')
    assert any(
        {item['ipBlock']['cidr'] for item in rule.get('to', []) if 'ipBlock' in item}
        == {'10.250.0.104/32', '10.250.0.220/32'}
        and {'protocol': 'UDP', 'port': 30443} in rule.get('ports', [])
        for rule in gateway_policy['spec']['egress']
    )

    edge = next(o for o in atlantic if o['kind'] == 'DaemonSet' and o['metadata']['name'] == 'among-clusters-edge')
    relay = next(c for c in edge['spec']['template']['spec']['containers'] if c['name'] == 'main-quic-relay')
    assert relay['image'] == ('docker.io/alpine/socat@'
                              'sha256:beb4a68d9e4fe6b0f21ea774a0fde6c31f580dde6368939ed70100c5385b015e')
    assert relay['args'] == ['UDP4-RECVFROM:30443,fork,reuseaddr',
                             'UDP4-SENDTO:223.159.210.222:8443']
    assert relay['ports'] == [{'name': 'main-quic', 'containerPort': 30443,
                               'hostPort': 30443, 'protocol': 'UDP'}]
    assert relay['securityContext'] == {
        'runAsNonRoot': True,
        'runAsUser': 65532,
        'runAsGroup': 65532,
        'allowPrivilegeEscalation': False,
        'readOnlyRootFilesystem': True,
        'capabilities': {'drop': ['ALL']},
    }

    policy = next(o for o in atlantic if o['kind'] == 'NetworkPolicy' and o['metadata']['name'] == 'among-clusters-edge')
    assert any({'protocol': 'UDP', 'port': 30443} in rule.get('ports', [])
               for rule in policy['spec']['ingress'])
    assert any({'ipBlock': {'cidr': '223.159.210.222/32'}} in rule.get('to', [])
               and {'protocol': 'UDP', 'port': 8443} in rule.get('ports', [])
               for rule in policy['spec']['egress'])


def test_sni_edge_is_explicitly_allowed_into_the_anytls_backend():
    """Public CIDR ingress does not cover Cilium's in-cluster Pod identities."""
    edge_objects = objects('releases/networking-native-atlantic-among-clusters/resources.yaml')
    edge = next(o for o in edge_objects if o['kind'] == 'DaemonSet'
                and o['metadata']['name'] == 'among-clusters-edge')
    access_objects = objects('releases/networking-native-atlantic-personal-access/resources.yaml')
    backend = next(o for o in access_objects if o['kind'] == 'Service'
                   and o['metadata']['name'] == 'personal-access-atlantic')
    port = next(p['port'] for p in backend['spec']['ports'] if p['name'] == 'anytls')
    policy = next(o for o in access_objects if o['kind'] == 'NetworkPolicy'
                  and o['metadata']['name'] == 'personal-access-atlantic')
    edge_peer = {
        'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': edge['metadata']['namespace']}},
        'podSelector': {'matchLabels': edge['spec']['selector']['matchLabels']},
    }
    assert any(rule.get('from') == [edge_peer]
               and rule.get('ports') == [{'port': port, 'protocol': 'TCP'}]
               for rule in policy['spec']['ingress']), 'The edge-to-backend hop needs a label-selected ingress rule'
    assert policy['spec']['podSelector']['matchLabels'] == backend['spec']['selector']
    edge_policy = next(o for o in edge_objects if o['kind'] == 'NetworkPolicy'
                       and o['metadata']['name'] == 'among-clusters-edge')
    backend_peer = {
        'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': backend['metadata']['namespace']}},
        'podSelector': {'matchLabels': backend['spec']['selector']},
    }
    assert any(backend_peer in rule.get('to', [])
               and {'port': port, 'protocol': 'TCP'} in rule.get('ports', [])
               for rule in edge_policy['spec']['egress']), 'Both policy directions must permit the same backend'
