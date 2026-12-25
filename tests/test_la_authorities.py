import json
from pathlib import Path

import yaml


def test_both_la_hosts_can_be_elected_as_nameservers():
    root = Path(__file__).resolve().parents[1]
    path = root / 'releases/networking-helm-public-edge-manager-regional-routing/resources.yaml'
    controller = next(o for o in yaml.safe_load_all(path.read_text())
                      if o and o['metadata']['name'] == 'public-edge-manager-controller')
    env = {e['name']: e.get('value') for e in controller['spec']['template']['spec']['containers'][0]['env']}
    authorities = {a['id']: a for a in json.loads(env['EXTERNAL_AUTHORITIES_JSON'])}
    policy = next(json.loads(o['data']['ROUTING_POLICY_JSON']) for o in yaml.safe_load_all(path.read_text())
                  if o and 'ROUTING_POLICY_JSON' in o.get('data', {}))
    edges = {c['id']: c['ip'] for area in policy['regions'].values() for c in area}
    # Published names, served as NS by the Atlantic authorities themselves.
    names = {'atlantic-la-1': 'ns-atlantic-la1.re8ch.com.', 'atlantic-la-2': 'ns-atlantic-la2.re8ch.com.'}
    for name, nameserver in names.items():
        assert authorities[name]['enabled'] is True
        assert authorities[name]['address'] == edges[name]
        assert authorities[name]['nameserver'] == nameserver
    assert int(env['MAX_NAMESERVERS']) >= 2
