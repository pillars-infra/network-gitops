from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]


def test_revocation_observer_has_only_exact_metadata_get_authority():
    objects = list(yaml.safe_load_all((ROOT / 'operations/releases/atlantic-grant-revocation-observer-rbac.yaml').read_text()))
    roles = [o for o in objects if o['kind'] in ('Role', 'ClusterRole')]
    assert len(roles) == 3
    head = 'among-clusters-re8ch-atlantic-headlamp-admin'
    mail = 'among-clusters-re8ch-atlantic-networking-mail-system'
    assert [(r['metadata'].get('namespace'), r['rules'][0]['resources'],
             r['rules'][0]['resourceNames']) for r in roles] == [
        ('among-clusters', ['serviceaccounts'], [head, mail]),
        ('mail-system', ['roles', 'rolebindings'], [mail]),
        (None, ['clusterroles', 'clusterrolebindings'], [head])]
    assert all(len(r['rules']) == 1 and r['rules'][0]['verbs'] == ['get'] for r in roles)
    for binding in objects[1::2]:
        assert binding['subjects'] == [{'apiGroup': 'rbac.authorization.k8s.io',
            'kind': 'User', 'name': 'github:repo:pillars-infra@334604858/network-gitops@1435935851:environment:release-executor-networking-atlantic'}]
