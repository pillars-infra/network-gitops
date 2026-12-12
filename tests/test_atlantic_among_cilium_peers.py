"""Among's own policies must declare node-addressed hops in identities Cilium enforces.

Under Cilium a NetworkPolicy ipBlock never selects cluster identities (the API
server, nodes, Pods), so each such ipBlock hop needs a matching among-owned
CiliumNetworkPolicy. Atlantic's global Cilium configuration is deliberately not
changed for this (no policy-cidr-match-mode=nodes).
"""
from pathlib import Path
import yaml

ROOT = Path(__file__).parents[1]
AMONG = 'releases/networking-native-atlantic-among-clusters/resources.yaml'


def objects(path):
    return [o for o in yaml.safe_load_all((ROOT / path).read_text()) if o]


def find(objs, kind, name):
    return next(o for o in objs if o['kind'] == kind and o['metadata']['name'] == name)


def cnp_allows(cnp, selector, entities, port):
    assert cnp['spec']['endpointSelector'] == {'matchLabels': selector}
    return any(set(entities) <= set(rule.get('toEntities', []))
               and any({'port': str(port), 'protocol': 'TCP'} in tp['ports'] for tp in rule.get('toPorts', []))
               for rule in cnp['spec']['egress'])


def test_agent_reaches_kube_apiserver_under_cilium():
    among = objects(AMONG)
    agent = find(among, 'Deployment', 'among-clusters-agent')
    selector = agent['spec']['selector']['matchLabels']
    policy = find(among, 'NetworkPolicy', 'among-clusters-agent')
    api_rule = next(r for r in policy['spec']['egress']
                    if r == {'ports': [{'protocol': 'TCP', 'port': 6443}]})
    api_port = api_rule['ports'][0]['port']
    cnp = find(among, 'CiliumNetworkPolicy', 'among-clusters-agent-kube-apiserver')
    assert cnp_allows(cnp, selector, ['kube-apiserver'], api_port)
    # The in-cluster Service address (kubernetes.default:443) is the path the client actually uses.
    assert cnp_allows(cnp, selector, ['kube-apiserver'], 443)


def test_edge_public_listeners_admit_in_cluster_sources_under_cilium():
    among = objects(AMONG)
    edge = find(among, 'DaemonSet', 'among-clusters-edge')
    selector = edge['spec']['selector']['matchLabels']
    listeners = {(p['containerPort'], p['protocol']) for c in edge['spec']['template']['spec']['containers']
                 for p in c.get('ports', []) if 'hostPort' in p}
    policy = find(among, 'NetworkPolicy', 'among-clusters-edge')
    world, = [r for r in policy['spec']['ingress'] if r['from'] == [{'ipBlock': {'cidr': '0.0.0.0/0'}}]]
    assert {(p['port'], p['protocol']) for p in world['ports']} == listeners
    cnp = find(among, 'CiliumNetworkPolicy', 'among-clusters-edge-cluster-ingress')
    assert cnp['spec']['endpointSelector'] == {'matchLabels': selector}
    rule, = cnp['spec']['ingress']
    assert rule['fromEntities'] == ['cluster']
    assert {(int(p['port']), p['protocol']) for tp in rule['toPorts'] for p in tp['ports']} == listeners


def test_edge_does_not_dial_its_own_hostport_address():
    """stalwart-flk shares flk's node address with the edge's hostPort 443, so a
    node-addressed edge -> stalwart allow would hairpin into the edge itself."""
    for cnp in (o for o in objects(AMONG) if o['kind'] == 'CiliumNetworkPolicy'):
        if cnp['spec']['endpointSelector']['matchLabels'].get('app.kubernetes.io/name') == 'among-clusters-edge':
            assert 'egress' not in cnp['spec']


def test_among_cilium_allows_are_allow_only_and_scoped():
    for cnp in (o for o in objects(AMONG) if o['kind'] == 'CiliumNetworkPolicy'):
        spec = cnp['spec']
        assert cnp['metadata']['namespace'] == 'among-clusters'
        assert set(spec) <= {'endpointSelector', 'egress', 'ingress'}, 'allow rules only, no deny'
        for rule in spec.get('egress', []):
            assert set(rule) == {'toEntities', 'toPorts'} and set(rule['toEntities']) <= {'kube-apiserver'}
            assert all(p['port'] in {'443', '6443'} for tp in rule['toPorts'] for p in tp['ports'])
        for rule in spec.get('ingress', []):
            assert set(rule) == {'fromEntities', 'toPorts'} and rule['fromEntities'] == ['cluster']


def test_contract_authorizes_the_among_cilium_allows():
    contract = yaml.safe_load((ROOT / 'contracts/networking-native-atlantic-among-clusters.yaml').read_text())
    auth = contract['spec']['authorization']
    assert 'cilium.io/CiliumNetworkPolicy' in auth['resources']
    for cnp in (o for o in objects(AMONG) if o['kind'] == 'CiliumNetworkPolicy'):
        assert cnp['metadata']['name'] in auth['objectNames']
        assert f"cilium.io/CiliumNetworkPolicy/among-clusters/{cnp['metadata']['name']}" in auth['forceConflictObjects']
