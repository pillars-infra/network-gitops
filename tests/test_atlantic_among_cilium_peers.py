"""Among's own policies must declare node-addressed hops in identities Cilium enforces.

Under Cilium a NetworkPolicy ipBlock never selects the API server or a node-local
(hostNetwork) endpoint, so each such ipBlock hop needs a matching among-owned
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
    api_rule = next(r for r in policy['spec']['egress'] if r['to'] == [{'ipBlock': {'cidr': '2.29.219.31/32'}}])
    api_port = api_rule['ports'][0]['port']
    cnp = find(among, 'CiliumNetworkPolicy', 'among-clusters-agent-kube-apiserver')
    assert cnp_allows(cnp, selector, ['kube-apiserver'], api_port)
    # The in-cluster Service address (kubernetes.default:443) is the path the client actually uses.
    assert cnp_allows(cnp, selector, ['kube-apiserver'], 443)


def test_edge_reaches_hostnetwork_stalwart_under_cilium():
    among = objects(AMONG)
    edge = find(among, 'DaemonSet', 'among-clusters-edge')
    selector = edge['spec']['selector']['matchLabels']
    mail = objects('releases/networking-native-atlantic-mail-system/resources.yaml')
    node_ip = find(mail, 'Service', 'stalwart-direct-mail')['spec']['externalIPs'][0]
    policy = find(among, 'NetworkPolicy', 'among-clusters-edge')
    assert any(r.get('to') == [{'ipBlock': {'cidr': f'{node_ip}/32'}}] for r in policy['spec']['egress'])
    assert not any('10.250.0.105/32' in str(r.get('to')) for r in policy['spec']['egress'])
    cnp = find(among, 'CiliumNetworkPolicy', 'among-clusters-edge-node-stalwart')
    assert cnp_allows(cnp, selector, ['host', 'remote-node'], 443)


def test_among_cilium_allows_are_allow_only_and_scoped():
    for cnp in (o for o in objects(AMONG) if o['kind'] == 'CiliumNetworkPolicy'):
        spec = cnp['spec']
        assert cnp['metadata']['namespace'] == 'among-clusters'
        assert set(spec) == {'endpointSelector', 'egress'}, 'no ingress, deny or cluster-wide rules'
        for rule in spec['egress']:
            assert set(rule['toEntities']) <= {'kube-apiserver', 'host', 'remote-node'}
            assert all(p['port'] in {'443', '6443'} for tp in rule['toPorts'] for p in tp['ports'])


def test_contract_authorizes_the_among_cilium_allows():
    contract = yaml.safe_load((ROOT / 'contracts/networking-native-atlantic-among-clusters.yaml').read_text())
    auth = contract['spec']['authorization']
    assert 'cilium.io/CiliumNetworkPolicy' in auth['resources']
    for cnp in (o for o in objects(AMONG) if o['kind'] == 'CiliumNetworkPolicy'):
        assert cnp['metadata']['name'] in auth['objectNames']
        assert f"cilium.io/CiliumNetworkPolicy/among-clusters/{cnp['metadata']['name']}" in auth['forceConflictObjects']
