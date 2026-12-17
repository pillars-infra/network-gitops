import json
from pathlib import Path
import yaml


def test_eighti_dns_uses_delegated_publicedge_health_gates():
    root = Path(__file__).resolve().parents[1]
    objects = yaml.safe_load_all((root / 'releases/networking-helm-public-edge-manager-regional-routing/resources.yaml').read_text())
    records = next(json.loads(o['data']['records.json']) for o in objects if o and 'records.json' in o.get('data', {}))
    entry = records['services']['eighti.service.re8ch.com.']
    assert entry == {'acceptedStatuses': [200], 'class': 'service-pilot', 'probePath': '/api/openapi.json', 'service': 'tools-service'}
    assert 'service.re8ch.com.' in records['zones']
