import json
from pathlib import Path

import yaml


def test_siren_uses_health_checked_service_dns():
    root = Path(__file__).resolve().parents[1]
    path = root / 'releases/networking-helm-public-edge-manager-regional-routing/resources.yaml'
    records = next(json.loads(o['data']['records.json']) for o in yaml.safe_load_all(path.read_text())
                   if o and 'records.json' in o.get('data', {}))
    host = 'siren.service.re8ch.com.'
    assert host not in records['externalRecords']
    assert records['services'][host] == {
        'acceptedStatuses': [200], 'service': 'siren-service',
        'class': 'service-pilot', 'probePath': '/healthz',
    }
