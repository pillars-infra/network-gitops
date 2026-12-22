import json
from pathlib import Path
import yaml


def test_catalog_dns_uses_delegated_publicedge_health_gates():
    root = Path(__file__).resolve().parents[1]
    objects = yaml.safe_load_all((root / 'releases/networking-helm-public-edge-manager-regional-routing/resources.yaml').read_text())
    records = next(json.loads(o['data']['records.json']) for o in objects if o and 'records.json' in o.get('data', {}))
    entry = records['services']['catalog-runtime.service.re8ch.com.']
    assert entry == {'acceptedStatuses': [200], 'class': 'service-pilot', 'probePath': '/.well-known/oauth-protected-resource/mcp', 'service': 'tools-service'}
    assert 'service.re8ch.com.' in records['zones']


def test_workload_registry_probes_unauthenticated_oci_challenge():
    root = Path(__file__).resolve().parents[1]
    objects = yaml.safe_load_all((root / 'releases/networking-helm-public-edge-manager-regional-routing/resources.yaml').read_text())
    records = next(json.loads(o['data']['records.json']) for o in objects if o and 'records.json' in o.get('data', {}))
    entry = records['services']['workload-images.service.re8ch.com.']
    assert entry == {'acceptedStatuses': [401], 'class': 'service-pilot', 'probePath': '/v2/', 'service': 'tools-service'}
