"""The broker ingress migration selects the actual Cloud workload, not its namespace."""
from pathlib import Path
import yaml

ROOT = Path(__file__).parents[1]


def policies():
    return {o['kind']: o for o in yaml.safe_load_all(
        (ROOT / 'clusters/re8ch/among-clusters-cloud-broker-access.yaml').read_text())
        if o['kind'] in {'NetworkPolicy', 'CiliumNetworkPolicy'}}


def test_kubernetes_policy_only_allows_current_cloud_workload():
    policy = policies()['NetworkPolicy']['spec']
    assert policy['podSelector']['matchLabels'] == {
        'app.kubernetes.io/name': 'among-clusters-credential-broker'}
    assert policy['policyTypes'] == ['Ingress']
    rule, = policy['ingress']
    assert rule['ports'] == [{'port': 8080, 'protocol': 'TCP'}]
    peer, = rule['from']
    def allowed(namespace, app):
        return all({'kubernetes.io/metadata.name': namespace}.get(k) == v
                   for k, v in peer['namespaceSelector']['matchLabels'].items()) and all(
                       {'app': app}.get(k) == v for k, v in peer['podSelector']['matchLabels'].items())
    assert allowed('ai-operations', 're8ch-cloud-platform')
    for namespace, app in [('ai-operations', 'cloud-platform-tool'),
                           ('ai-operations', 'other-workload'),
                           ('tenant-infrastructure', 'tenant-api'),
                           ('other-namespace', 're8ch-cloud-platform')]:
        assert not allowed(namespace, app)


def test_cilium_policy_has_same_exact_source_and_destination_scope():
    policy = policies()['CiliumNetworkPolicy']['spec']
    assert policy['endpointSelector']['matchLabels'] == {
        'app.kubernetes.io/name': 'among-clusters-credential-broker'}
    rule, = policy['ingress']
    peer, = rule['fromEndpoints']
    assert peer == {'matchLabels': {
        'k8s:app': 're8ch-cloud-platform',
        'k8s:io.kubernetes.pod.namespace': 'ai-operations'}}
    assert rule['toPorts'] == [{'ports': [{'port': '8080', 'protocol': 'TCP'}]}]
    assert set(rule) == {'fromEndpoints', 'toPorts'}
    assert set(policy) == {'endpointSelector', 'ingress'}


def test_existing_policy_names_and_exact_native_projection_are_retained():
    source = policies()
    rendered = {o['kind']: o for o in yaml.safe_load_all((ROOT /
        'releases/networking-native-credential-broker/resources.yaml').read_text())
        if o['metadata']['name'] == 'among-clusters-broker-tool-access'}
    assert rendered == source
    assert all(o['metadata'] == {'name': 'among-clusters-broker-tool-access',
        'namespace': 'credential-broker'} for o in source.values())


def test_bounded_release_binds_only_reviewed_grant_to_actual_cloud_sa():
    objects = {o['kind']: o for o in yaml.safe_load_all((ROOT /
        'clusters/re8ch/among-clusters-cloud-broker-access.yaml').read_text())
        if o['metadata']['namespace']=='byoc-pilot'}
    role, binding = objects['Role'], objects['RoleBinding']
    assert role['metadata']['namespace'] == binding['metadata']['namespace'] == 'byoc-pilot'
    assert role['rules'] == [{'apiGroups': ['peering.re8ch.com'],
        'resources': ['managedaccessgrants'],
        'resourceNames': ['re8ch-atlantic-cloud-admin'], 'verbs': ['get', 'use']},
        {'apiGroups': ['peering.re8ch.com'], 'resources': ['serviceadvertisements'],
         'resourceNames': ['re8ch-atlantic-default-kubernetes'], 'verbs': ['get']},
        {'apiGroups': ['peering.re8ch.com'], 'resources': ['importedservices'],
         'resourceNames': ['re8ch-atlantic-default-kubernetes-re8ch-atlantic'], 'verbs': ['get']},
        {'apiGroups': ['peering.re8ch.com'], 'resources': ['peers'],
         'resourceNames': ['re8ch-atlantic'], 'verbs': ['get']},
        {'apiGroups':['peering.re8ch.com'], 'resources':['clusteridentities'],
         'resourceNames':['re8ch'], 'verbs':['get']}]
    assert binding['subjects'] == [{'kind': 'ServiceAccount',
        'name': 're8ch-cloud-platform', 'namespace': 'ai-operations'}]
    assert binding['roleRef'] == {'apiGroup': 'rbac.authorization.k8s.io',
        'kind': 'Role', 'name': role['metadata']['name']}
    assert role['metadata']['annotations']['peering.re8ch.com/reviewed-grant-uid'] == (
        '38dfc3fb-3792-4dae-87e9-6be9bad42f2c')
    ledger = __import__('json').loads((ROOT / 'operations/releases/native-authority.json').read_text())
    release = next(item for item in ledger['releases']
                   if item['releaseId'] == 'networking-native-byoc-pilot')
    assert 'rbac.authorization.k8s.io/Role/byoc-pilot/re8ch-cloud-platform-atlantic-broker' in release['inventory']
    assert 'rbac.authorization.k8s.io/RoleBinding/byoc-pilot/re8ch-cloud-platform-atlantic-broker' in release['inventory']
    assert {'apiGroups': ['rbac.authorization.k8s.io'], 'resources': ['roles'],
            'resourceNames': ['re8ch-cloud-platform-atlantic-broker'],
            'verbs': ['get', 'patch', 'escalate', 'bind']} in release['rules']
    assert {'apiGroups': ['rbac.authorization.k8s.io'], 'resources': ['rolebindings'],
            'resourceNames': ['re8ch-cloud-platform-atlantic-broker'],
            'verbs': ['get', 'patch']} in release['rules']


def test_self_api_metadata_is_exact_namespace_and_name_only():
    objects={o['kind']:o for o in yaml.safe_load_all((ROOT /
        'clusters/re8ch/among-clusters-cloud-broker-access.yaml').read_text())
        if o['metadata']['namespace']=='default'}
    role,binding=objects['Role'],objects['RoleBinding']
    assert role['rules']==[{'apiGroups':[''], 'resources':['services'],
        'resourceNames':['kubernetes'], 'verbs':['get']}]
    assert binding['subjects']==[{'kind':'ServiceAccount',
        'namespace':'ai-operations','name':'re8ch-cloud-platform'}]
    assert binding['roleRef']['name']==role['metadata']['name']
    ledger=__import__('json').loads((ROOT/'operations/releases/native-authority.json').read_text())
    assert role in ledger['platformBootstrap'] and binding in ledger['platformBootstrap']


def test_bind_is_limited_to_the_exact_reviewed_broker_role():
    import json
    ledger = json.loads((ROOT / 'operations/releases/native-authority.json').read_text())
    holders = [(r['releaseId'], rule) for r in ledger['releases'] for rule in r['rules']
               if 'bind' in rule['verbs']]
    assert len(holders) == 1
    release, rule = holders[0]
    assert release == 'networking-native-byoc-pilot'
    assert rule['apiGroups'] == ['rbac.authorization.k8s.io']
    assert rule['resources'] == ['roles']
    assert rule['resourceNames'] == ['re8ch-cloud-platform-atlantic-broker']
    assert rule['verbs'] == ['get', 'patch', 'escalate', 'bind']
