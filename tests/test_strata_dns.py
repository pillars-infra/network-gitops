import json
from pathlib import Path

import yaml


def test_strata_alias_is_external_only():
    root = Path(__file__).resolve().parents[1]
    path = root / 'releases/networking-helm-public-edge-manager-regional-routing/resources.yaml'
    records = next(json.loads(o['data']['records.json']) for o in yaml.safe_load_all(path.read_text())
                   if o and 'records.json' in o.get('data', {}))
    host = 'strata.service.re8ch.com.'
    assert host not in records['services']
    assert records['externalRecords'][host] == [{
        'externalCDN': True, 'provider': 'cloudflare-pages',
        'type': 'CNAME', 'value': 'image-website-16t.pages.dev.',
    }]
