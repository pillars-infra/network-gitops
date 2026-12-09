from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]


def test_only_affected_managed_grants_are_revoked_in_release():
    objects = list(yaml.safe_load_all((ROOT / 'releases/networking-native-byoc-pilot/resources.yaml').read_text()))
    names = {'re8ch-atlantic-headlamp-admin', 're8ch-atlantic-networking-mail-system'}
    affected = [o for o in objects if o and o['kind'] == 'ManagedAccessGrant'
                and o['metadata']['name'] in names]
    assert {o['metadata']['name'] for o in affected} == names
    assert all(o['metadata']['namespace'] == 'byoc-pilot' and o['spec']['revoked'] is True for o in affected)


def test_emergency_patch_only_suspends_credential_broker():
    patch = yaml.safe_load((ROOT / 'operations/security/among-credential-broker-suspend.yaml').read_text())
    assert patch == {'apiVersion': 'apps/v1', 'kind': 'Deployment',
        'metadata': {'name': 'among-clusters-credential-broker', 'namespace': 'credential-broker'},
        'spec': {'replicas': 0}}
