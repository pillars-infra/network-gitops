from pathlib import Path
import yaml

ROOT = Path(__file__).parents[1]


def test_existing_tenant_route_selects_native_catalog_without_cross_namespace_grants():
    for path in ['clusters/re8ch/resources.yaml', 'releases/networking-native-toolhive-system/resources.yaml']:
        route = next(d for d in yaml.safe_load_all((ROOT / path).read_text()) if isinstance(d, dict) and d.get('kind') == 'HTTPRoute' and d['metadata']['name'] == 'tools-service-tenant-mcp')
        assert route['metadata']['namespace'] == 'toolhive-system'
        rules = [r for r in route['spec']['rules'] if any(m.get('path') == {'type': 'Exact', 'value': '/tenant-native/toolhive-canary/mcp'} for m in r.get('matches', []))]
        assert len(rules) == 1
        assert rules[0]['backendRefs'] == [{'name': 'vmcp-re8ch-native', 'port': 4483}]
        assert rules[0]['filters'] == [{'type': 'URLRewrite', 'urlRewrite': {'path': {'type': 'ReplaceFullPath', 'replaceFullPath': '/mcp'}}}]
        assert len(route['spec']['rules']) == 1
        assert all(b['name'] != 'vmcp-tenant-vmcp' for r in route['spec']['rules'] for b in r['backendRefs'])


def test_cutover_keeps_canary_and_canonical_on_the_same_fixed_backend():
    for path in ['clusters/re8ch/resources.yaml', 'releases/networking-native-toolhive-system/resources.yaml']:
        route = next(d for d in yaml.safe_load_all((ROOT / path).read_text()) if isinstance(d, dict) and d.get('kind') == 'HTTPRoute' and d['metadata']['name'] == 'tools-service-tenant-mcp')
        assert {m['path']['value'] for m in route['spec']['rules'][0]['matches']} == {'/tenant-native/toolhive-canary/mcp', '/tenant-native/mcp'}
