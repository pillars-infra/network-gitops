import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RENDERED = ROOT / 'releases/networking-helm-public-edge-manager-regional-routing/resources.yaml'


def workload(name):
    return next(o for o in yaml.safe_load_all(RENDERED.read_text())
                if o and o['kind'] == 'Deployment' and o['metadata']['name'] == name)


def env(name):
    container = workload(name)['spec']['template']['spec']['containers'][0]
    return {e['name']: e.get('value') for e in container['env']}


def test_authorities_are_screened_not_listed():
    controller = env('public-edge-manager-controller')
    assert json.loads(controller['EXCLUDED_AUTHORITY_NODE_NAMES_JSON']) == ['r640']
    assert int(controller['MINIMUM_AUTHORITY_CAPACITY_MBPS']) == 100
    enabled = {a['id'] for a in json.loads(controller['EXTERNAL_AUTHORITIES_JSON']) if a['enabled']}
    assert enabled == {'atlantic-la-1', 'atlantic-la-2'}


def test_records_are_published_on_one_exact_path():
    name = 'public-edge-manager-records-publisher'
    assert env(name)['CLUSTER_REF'] == 're8ch'
    folder = ROOT / 'customers/access/authority-records'
    route = yaml.safe_load((folder / 'route.yaml').read_text())
    rule, = route['spec']['rules']
    assert rule['matches'] == [{'path': {'type': 'Exact', 'value': '/v1/authority-records'}}]
    assert rule['backendRefs'][0]['name'] == name
    assert 'PRIVATE' not in (folder / 're8ch.pem').read_text()
