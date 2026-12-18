"""Project exact Agent bootstrap facts without publishing credentials or env values."""
import json
import ipaddress
import re
import subprocess
import sys
from pathlib import Path

import yaml

EXPECTED_IMAGE = 'ghcr.io/among-clusters/among-clusters@sha256:27288e43138c052e9804600c512f296832b2037ea9a016e04a08adb4bb024629'


def project(deployment):
    metadata = deployment['metadata']
    if metadata['namespace'] != 'among-clusters' or metadata['name'] != 'among-clusters-agent':
        raise ValueError('unexpected bootstrap object')
    containers = deployment['spec']['template']['spec']['containers']
    if len(containers) != 1:
        raise ValueError('unexpected Agent container layout')
    container = containers[0]
    status = deployment.get('status', {})
    env = {item['name']: item.get('value', '') for item in container.get('env', [])}
    return {'uid': metadata['uid'], 'generation': metadata['generation'],
            'rollout': {key: status.get(key, 0) for key in ['observedGeneration', 'replicas', 'updatedReplicas', 'readyReplicas', 'availableReplicas', 'unavailableReplicas']},
            'desiredReplicas': deployment['spec'].get('replicas', 1),
            'reviewedImage': container['image'] == EXPECTED_IMAGE,
            'clusterIdentityMatches': env.get('CLUSTER_ID') == 're8ch-atlantic',
            'brokerConfigured': bool(env.get('BROKER_ENDPOINT')),
            'brokerEndpointMatches': env.get('BROKER_ENDPOINT') == 'https://among-clusters.service.re8ch.com/broker',
            'syncIntervalMatches': env.get('SYNC_INTERVAL') == '1m'}


def classify_logs(value):
    result = []
    for line in value.splitlines():
        category = None
        if 'local customer approval' in line: category = 'local-approval'
        elif 'no authenticated' in line.lower() or 'authenticated session unavailable' in line.lower(): category = 'peer-session'
        elif 'x509:' in line.lower() or 'tls handshake' in line.lower(): category = 'tls'
        elif 'unauthorized' in line.lower() and 'managed access:' not in line: category = 'authentication'
        elif 'session heartbeat' in line.lower(): category = 'heartbeat'
        elif 'peer session' in line and 'selected endpoint' in line: category = 'connected'
        elif 'peer session' in line and 'closed:' in line: category = 'session-closed'
        elif 'forbidden' in line.lower(): category = 'kubernetes-authorization'
        elif 'credential broker public key unavailable' in line: category = 'broker-public-key'
        elif 'grant polling requires' in line: category = 'grant-protocol'
        elif 'no such host' in line.lower(): category = 'dns'
        elif any(x in line.lower() for x in ['deadline', 'timeout']): category = 'timeout'
        elif any(x in line.lower() for x in ['connection refused', 'connection reset', 'no route']): category = 'connection'
        elif 'managed access:' in line: category = 'managed-access-error'
        if category:
            item = {'category': category}
            match = re.search(r'(credential broker|hub) returned ([1-5][0-9]{2})', line)
            if match: item.update(upstream=match[1], status=int(match[2]))
            item['resources'] = [x for x in ['kube-root-ca.crt', 'configmaps', 'serviceaccounts/token', 'clusterroles', 'rolebindings', 'secrets'] if x in line]
            result.append(item)
    return result


def observer_facts(runner=subprocess.run):
    # Ask this exact original principal; never grant permission or switch identity.
    def run(args):
        try:
            return runner(['kubectl', '--request-timeout=10s', *args], capture_output=True, text=True, timeout=15, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
    permissions = {}
    for key, args in {'pods': ['list', 'pods'], 'logs': ['get', 'pods', '--subresource=log']}.items():
        r = run(['auth', 'can-i', *args, '-n', 'among-clusters'])
        answer = r.stdout.strip() if r else ''
        permissions[key] = answer == 'yes' if answer in {'yes', 'no'} else None
    result = {'observerPermissions': permissions}
    if permissions['pods'] is not True:
        return result
    r = run(['get', 'pods', '-n', 'among-clusters', '-l', 'app.kubernetes.io/name in (among-clusters-agent,among-clusters-gateway)', '-o', 'json'])
    if not r or r.returncode:
        result['podMetadataRead'] = 'failed'
        return result
    pods = []
    for pod in json.loads(r.stdout).get('items', []):
        name = pod['metadata']['name']
        match = re.fullmatch(r'among-clusters-(agent|gateway)-[a-z0-9-]+', name)
        if not match:
            continue
        component = match.group(1)
        if pod['metadata'].get('labels', {}).get('app.kubernetes.io/name') != 'among-clusters-' + component:
            continue
        item = {'component': component, 'phase': pod.get('status', {}).get('phase'),
                'containers': [{k: c.get(k) for k in ('ready', 'restartCount')}
                               for c in pod.get('status', {}).get('containerStatuses', [])
                               if c.get('name') == component]}
        if permissions['logs'] is True:
            endpoint = (f'/api/v1/namespaces/among-clusters/pods/{name}/log?container={component}'
                        '&tailLines=100&sinceSeconds=600&limitBytes=65536')
            logs = run(['get', '--raw', endpoint])
            item['logRead'] = 'success' if logs and not logs.returncode else 'failed'
            if logs and not logs.returncode: item['safeErrors'] = classify_logs(logs.stdout)
        pods.append(item)
    result['pods'] = pods
    return result


def session_delta(actual, expected):
    # Mirror the native gateway's endpoints-first fallback and scheme handling.
    def normalized(session):
        endpoints = session.get('endpoints') or [session.get('endpoint', '')]
        return [value.removeprefix('quic://') for value in endpoints if value]
    if not isinstance(actual, list) or not all(isinstance(item, dict) for item in actual):
        return {'valid': False}
    peer = expected[0]
    reviewed = normalized(peer)
    matching = [item for item in actual if item.get('expectedSPIFFEID') == peer['expectedSPIFFEID']]
    result = {'sessions': len(actual), 'matchingIdentity': len(matching)}
    if len(matching) != 1:
        return result
    try:
        current = normalized(matching[0])
    except (AttributeError, TypeError):
        return {'valid': False}
    result.update(candidateCount=len(current), matchingCandidates=len(set(current) & set(reviewed)),
                  sameOrder=current == reviewed,
                  sameSet=set(current) == set(reviewed),
                  reviewedPositions=[item in current for item in reviewed],
                  newCandidates=len(set(current) - set(reviewed)))
    return result


def gateway_comparison(obj):
    source = Path(__file__).resolve().parents[2] / 'releases/networking-native-atlantic-among-clusters/resources.yaml'
    with source.open() as stream:
        reference, = (d for d in yaml.safe_load_all(stream) if d and d.get('kind') == 'Deployment'
                      and d['metadata']['name'] == 'among-clusters-gateway')
    def project_gateway(deployment):
        gateway, = (c for c in deployment['spec']['template']['spec']['containers'] if c['name'] == 'gateway')
        env = {e['name']: e.get('value') for e in gateway.get('env', [])}
        return {key: json.loads(env[key]) if key.endswith('_JSON') else env[key]
                for key in ('LISTENER_ENABLED', 'PEER_SESSIONS_JSON', 'PEER_IDENTITIES_JSON',
                            'IMPORTS_JSON', 'EXPORTS_JSON')} | {'image': gateway['image']}
    try:
        actual = project_gateway(obj)
    except (KeyError, TypeError, ValueError):
        return {'configurationReadable': False}
    expected = project_gateway(reference)
    return {'configurationReadable': True,
            'sessionDelta': session_delta(actual['PEER_SESSIONS_JSON'], expected['PEER_SESSIONS_JSON']),
            'matchesReviewed': {
        key: actual[key] == value for key, value in expected.items()}}


def egress_coverage(deployment, policy):
    """Inspect only explicit UDP ipBlock coverage. Other policies may also allow traffic."""
    spec = policy['spec']
    selector = spec['podSelector']
    template = deployment['spec']['template']
    if selector.get('matchExpressions') or template['spec'].get('hostNetwork'):
        return {'state': 'unsupported'}
    if any(template['metadata']['labels'].get(k) != v for k, v in selector.get('matchLabels', {}).items()):
        return {'state': 'selector-mismatch'}
    gateway, = (c for c in template['spec']['containers'] if c['name'] == 'gateway')
    raw, = (item['value'] for item in gateway['env'] if item['name'] == 'PEER_SESSIONS_JSON')
    session, = json.loads(raw)
    def match(value):
        host, _, port = value.removeprefix('quic://').rpartition(':')
        try:
            address = ipaddress.ip_address(host.strip('[]'))
            port = int(port)
        except ValueError:
            return 'unresolved'
        for rule in spec.get('egress', []):
            if rule.get('ports') and not any(
                p.get('protocol', 'TCP') == 'UDP' and
                ('port' not in p or (isinstance(p['port'], int) and p['port'] <= port <= p.get('endPort', p['port'])))
                for p in rule['ports']
            ):
                continue
            if not rule.get('to'):
                return 'all-destinations'
            for peer in rule['to']:
                block = peer.get('ipBlock')
                if block and address in ipaddress.ip_network(block['cidr']) and not any(
                    address in ipaddress.ip_network(excluded) for excluded in block.get('except', [])
                ):
                    return 'explicit'
        return 'no-explicit-match'
    values = session.get('endpoints') or [session.get('endpoint', '')]
    return {'state': 'compared', 'udpCoverage': [match(v) for v in values]}


def compare_policy(obj, runner):
    try:
        response = runner(['kubectl', '--request-timeout=10s', 'get', 'networkpolicy',
                           'among-clusters-gateway', '-n', 'among-clusters', '-o', 'json'],
                          capture_output=True, text=True, timeout=15)
        if not response.returncode:
            return egress_coverage(obj, json.loads(response.stdout))
    except (OSError, subprocess.TimeoutExpired, KeyError, ValueError, TypeError, AttributeError):
        pass
    return {'state': 'unavailable'}


def gateway_facts(runner=subprocess.run):
    try:
        response = runner(['kubectl', '--request-timeout=10s', 'get', 'deployment',
                           'among-clusters-gateway', '-n', 'among-clusters', '-o', 'json'],
                          capture_output=True, text=True, timeout=15)
        if response.returncode:
            return {'read': 'forbidden' if 'Forbidden' in response.stderr else 'failed'}
        obj = json.loads(response.stdout)
        status = obj.get('status', {})
        facts = gateway_comparison(obj)
        if facts.get('configurationReadable'):
            facts['namedEgressPolicy'] = compare_policy(obj, runner)
        return {'read': 'ok', **facts, 'generation': obj['metadata']['generation'],
                'desired': obj['spec'].get('replicas', 1),
                **{key: status.get(key, 0) for key in
                   ('observedGeneration', 'updatedReplicas', 'readyReplicas', 'availableReplicas')}}
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError):
        return {'read': 'unavailable'}


if __name__ == '__main__':
    from atlantic_fabric_authority import fabric_authority

    facts = project(json.load(sys.stdin)) | observer_facts()
    facts["gateway"] = gateway_facts()
    if sys.argv[1:] == ["--atlantic-observe"]:
        facts["fabricAuthority"] = fabric_authority()
    print(json.dumps(facts, sort_keys=True))
