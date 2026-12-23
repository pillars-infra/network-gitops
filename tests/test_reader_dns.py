import json
from pathlib import Path

import yaml


def test_reader_only_delegates_dns01():
    root = Path(__file__).resolve().parents[1]
    source = root / 'releases/networking-helm-public-edge-manager-regional-routing/resources.yaml'
    records = next(json.loads(o['data']['records.json']) for o in yaml.safe_load_all(source.read_text())
                   if o and 'records.json' in o.get('data', {}))
    host = 'workload-inputs-reader.service.re8ch.com.'
    assert host not in records['services']
    assert host not in records['externalRecords']
    assert records['externalRecords']['_acme-challenge.' + host] == [{
        'externalCDN': True, 'provider': 'cloudflare-dns01', 'type': 'CNAME',
        'value': '_acme-challenge.workload-inputs-reader.re8ch.com.',
    }]
