"""Execute the shipped shell helper with real jq and isolated fake FRR metadata."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import textwrap

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def source():
    return next(d for d in yaml.safe_load_all((ROOT/'clusters/re8ch/resources.yaml').read_text())
                if d and d.get('kind') == 'ConfigMap' and d['metadata']['name'] == 'podcidr-fabric-reconciler')


def node(name='local', cidrs=None, *, missing=False, uid='node-uid'):
    item = {'metadata': {'name': name, 'uid': uid, 'resourceVersion': '123', 'ownerReferences': [{'apiVersion': 'v1', 'kind': 'Node', 'name': name, 'uid': 'kube-node-uid'}]},
            'spec': {'ipam': {'pools': {}}}}
    if not missing:
        item['spec']['ipam']['pools']['allocated'] = [{'pool': 'apps', 'cidrs': cidrs or []}]
    return item


def ledger(prefixes, uid='node-uid'):
    return {'version': 1, 'nodeName': 'local', 'sourceUID': uid, 'sourceResourceVersion': '99', 'ownerNodeUID': 'kube-node-uid', 'prefixes': prefixes}


def run_helper(tmp_path, nodes, previous=None, desired='10.42.1.0/24\n10.68.1.0/24',
               static=None, bgp=None, program=None, members=None, configured=None, node_name="local"):
    helper = tmp_path/'helper.sh'
    helper.write_text(source()['data']['owned-prefixes.sh'])
    inventory = tmp_path/'inventory.json'
    inventory.write_text(json.dumps({'nodes': [{'name': n, 'asn': 65001 + i} for i, n in enumerate(members or [node_name, 'other'])], 'routeServers': []}))
    helper.write_text(helper.read_text().replace('/config/inventory.json', str(inventory)))
    snapshot = tmp_path/'snapshot.json'
    snapshot.write_text(json.dumps({'items': nodes}))
    state = tmp_path/'state'/'owned.json'
    if previous is not None:
        state.parent.mkdir()
        state.write_text(json.dumps(previous))
    (tmp_path/'static.json').write_text(json.dumps(static or {}))
    (tmp_path/'bgp.json').write_text(json.dumps(bgp or {}))
    prefixes = list(dict.fromkeys((previous or {}).get('prefixes', []) + [v for v in desired.splitlines() if v] + list((static or {}).keys())))
    if configured is None:
        configured = '\n'.join([f'ip route {v} Null0 254' for v in prefixes] + ['router bgp 4200010001', ' address-family ipv4 unicast'] + [f'  network {v}' for v in prefixes]) + '\n'
    (tmp_path/'frr-config.txt').write_text(configured)
    calls = tmp_path/'calls'
    script = '''set -eu
. "$HELPER"
host() {
  printf '%s\\n' "$*" >> "$CALLS"
  case "$*" in
    *'show running-config'*) cat "$TEST_FRR_CONFIG" ;;
    *'show ip route '*) cat "$STATIC" ;;
    *'show bgp ipv4 unicast '*) cat "$BGP" ;;
    *) return 1 ;;
  esac
}
prepare_owned_prefix_reconciliation
'''
    script += program or '''
retired_prefix_routes
retired_prefix_networks
commit_owned_prefix_reconciliation
'''
    env = {**os.environ, 'HELPER': str(helper), 'NODE_NAME': node_name, 'cilium_nodes': str(snapshot),
           'owned_prefix_ledger': str(state), 'owned_pod_cidrs': desired,
           'STATIC': str(tmp_path/'static.json'), 'TEST_FRR_CONFIG': str(tmp_path/'frr-config.txt'), 'asn': '4200010001', 'BGP': str(tmp_path/'bgp.json'), 'CALLS': str(calls)}
    result = subprocess.run(['sh', '-c', script], env=env, text=True, capture_output=True)
    return result, json.loads(state.read_text()) if state.exists() else None, calls.read_text() if calls.exists() else ''


def blackhole(prefix, *, distance=254):
    return {prefix: [{'protocol': 'static', 'distance': distance, 'nexthops': [{'blackhole': True}]}]}


def test_multiple_allocations_are_kept_and_only_previous_owned_are_withdrawn(tmp_path):
    result, state, calls = run_helper(tmp_path, [node(cidrs=['10.68.1.0/24', '10.68.22.0/24'])],
                                    ledger(['10.42.1.0/24', '10.68.12.0/24']),
                                    desired='10.42.1.0/24\n10.68.1.0/24\n10.68.22.0/24')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ['no ip route 10.68.12.0/24 Null0 254', 'no network 10.68.12.0/24']
    assert state == ledger(['10.42.1.0/24', '10.68.1.0/24', '10.68.22.0/24']) | {'sourceResourceVersion': '123'}
    assert all(line == 'vtysh -c show running-config' for line in calls.splitlines())


@pytest.mark.parametrize('snapshot', [[], [node(missing=True)], [node(cidrs=['10.68.1.0/24']), node('other', ['10.68.1.0/24'])]])
def test_unknown_or_conflicting_allocations_do_not_withdraw_or_replace_ledger(tmp_path, snapshot):
    previous = ledger(['10.42.1.0/24', '10.68.12.0/24'])
    result, state, _ = run_helper(tmp_path, snapshot, previous)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ''
    assert state == previous


def test_authoritative_empty_allocations_withdraw_previous_multi_pool_prefixes(tmp_path):
    result, state, _ = run_helper(tmp_path, [node(cidrs=[])],
                                  ledger(['10.42.1.0/24', '10.68.1.0/24', '10.68.22.0/24']), desired='10.42.1.0/24')
    assert result.returncode == 0, result.stderr
    assert 'no network 10.68.1.0/24' in result.stdout and 'no network 10.68.22.0/24' in result.stdout
    assert state['prefixes'] == ['10.42.1.0/24']


def test_bootstrap_only_reassigned_exact_local_origin_and_null0_pair(tmp_path):
    prefix = '10.68.12.0/24'
    result, state, calls = run_helper(tmp_path, [node(cidrs=['10.68.1.0/24']), node('other', [prefix])],
                                    static=blackhole(prefix), bgp={'paths': [{'local': True, 'sourced': True}]})
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f'no ip route {prefix} Null0 254', f'no network {prefix}']
    assert f'show ip route {prefix} json' in calls and f'show bgp ipv4 unicast {prefix} json' in calls


@pytest.mark.parametrize('other,route,bgp', [
    ('unknown', blackhole('10.68.12.0/24'), {'paths': [{'local': True, 'sourced': True}]}),
    ('other', blackhole('10.68.12.0/24', distance=10), {'paths': [{'local': True, 'sourced': True}]}),
    ('other', blackhole('10.68.12.0/24'), {'paths': [{'valid': True}]}),
    ('other', {}, {'paths': [{'local': True, 'sourced': True}]}),
])
def test_unowned_provider_static_or_learned_routes_are_not_withdrawn(tmp_path, other, route, bgp):
    result, _, _ = run_helper(tmp_path, [node(cidrs=['10.68.1.0/24']), node(other, ['10.68.12.0/24'])], static=route, bgp=bgp)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ''


@pytest.mark.parametrize('previous', [ledger(['10.68.1.0/24']) | {'ownerNodeUID': 'replaced-node'}, {'version': 1},
                                      ledger(['10.68.1.0/24; echo unsafe'])])
def test_replaced_node_uid_or_corrupt_ledger_fails_before_frr(tmp_path, previous):
    result, state, calls = run_helper(tmp_path, [node(cidrs=['10.68.1.0/24'])], previous)
    assert result.returncode != 0
    assert calls == '' and state == previous


def test_failed_frr_batch_keeps_previous_durable_ownership(tmp_path):
    previous = ledger(['10.68.12.0/24'])
    result, state, _ = run_helper(tmp_path, [node(cidrs=['10.68.1.0/24'])], previous,
                                  program='false\ncommit_owned_prefix_reconciliation\n')
    assert result.returncode != 0 and state == previous


def test_successful_replay_has_no_retired_prefixes_and_empty_ledger_is_valid(tmp_path):
    result, state, _ = run_helper(tmp_path, [node(cidrs=[])], ledger([]), desired='')
    assert result.returncode == 0, result.stderr
    assert result.stdout == '' and state['prefixes'] == []


def test_every_fabric_peer_map_rewrites_admitted_transit_to_peer_reachable_address(tmp_path):
    result, _, _ = run_helper(tmp_path, [node(cidrs=[])], program='''
fabric_route_server_next_hop_maps 192.0.2.1 192.0.2.2 192.0.2.3
fabric_peer_next_hop 192.0.2.4
''')
    assert result.returncode == 0, result.stderr
    for mode, address in [('IDENTITY', '192.0.2.1'), ('TRANSPORT', '192.0.2.2'), ('INTERCONNECT', '192.0.2.3')]:
        assert f'route-map POD-FABRIC-RR-{mode}-OUT permit 10\nmatch ip address prefix-list POD-FABRIC-OUT\nset ip next-hop {address}' in result.stdout
        assert f'no route-map POD-FABRIC-RR-{mode}-OUT permit 20' in result.stdout
    assert result.stdout.endswith('no neighbor 192.0.2.4 attribute-unchanged next-hop\nneighbor 192.0.2.4 next-hop-self force\nneighbor 192.0.2.4 route-map POD-FABRIC-ALLOC-IN in\n')


def test_allocated_prefix_requires_its_actual_origin_even_through_transit(tmp_path):
    result, _, _ = run_helper(tmp_path,
        [node(cidrs=['10.68.1.0/24']), node('other', ['10.68.2.0/24'])],
        program='fabric_route_server_next_hop_maps 192.0.2.1 192.0.2.2 192.0.2.3\nfabric_peer_next_hop 192.0.2.4\n')
    assert result.returncode == 0, result.stderr
    text = result.stdout
    assert 'bgp as-path access-list POD-FABRIC-ALLOC-AS-65002 seq 5 permit _65002$' in text
    assert 'ip prefix-list POD-FABRIC-ALLOC-AS-65002 seq 10 permit 10.68.2.0/24' in text
    assert ('route-map POD-FABRIC-ALLOC-IN permit 30\n'
            'match ip address prefix-list POD-FABRIC-ALLOC-AS-65002\n'
            'match as-path POD-FABRIC-ALLOC-AS-65002\nexit\n'
            'route-map POD-FABRIC-ALLOC-IN deny 40\n'
            'match ip address prefix-list POD-FABRIC-ALLOC-AS-65002\nexit') in text
    assert text.index('POD-FABRIC-ALLOC-IN deny 40') < text.index('POD-FABRIC-ALLOC-IN permit 65000')
    assert 'route-map POD-FABRIC-ALLOC-IN permit 65000\nmatch ip address prefix-list POD-FABRIC-OUT\nexit' in text


@pytest.mark.parametrize('unknown', ['missing-owner', 'conflicting-prefix'])
def test_unknown_import_authority_does_not_replace_or_detach_existing_policy(tmp_path, unknown):
    remote = node('other', ['10.68.2.0/24'])
    if unknown == 'missing-owner':
        remote['metadata'].pop('ownerReferences')
    else:
        remote['spec']['ipam']['pools']['allocated'][0]['cidrs'] = ['10.68.1.0/24']
    result, _, _ = run_helper(tmp_path, [node(cidrs=['10.68.1.0/24']), remote],
        program='fabric_route_server_next_hop_maps 192.0.2.1 192.0.2.2 192.0.2.3\nfabric_peer_next_hop 192.0.2.4\n')
    assert result.returncode == 0, result.stderr
    assert 'POD-FABRIC-ALLOC-IN' not in result.stdout


def test_import_policy_readback_checks_bgp_rules_not_other_daemon_or_exit_code(tmp_path):
    expected = {'sequenceNumber': 65000, 'type': 'permit',
                'matchClauses': ['ip address prefix-list POD-FABRIC-OUT'], 'setClauses': []}
    zebra = json.dumps({'ZEBRA': {'POD-FABRIC-ALLOC-IN': {'rules': [expected]}}})
    wrong = json.dumps({'BGP': {'POD-FABRIC-ALLOC-IN': {'rules': []}}})
    result, state, _ = run_helper(tmp_path, [node(cidrs=[])], program=f'''
fabric_allocation_import_maps >/dev/null
host() {{ printf '%s\\n' '{zebra}' '{wrong}'; }}
verify_fabric_allocation_import_policy
''')
    assert result.returncode != 0 and state is None


def test_import_policy_readback_accepts_exact_bgp_rules_in_multi_daemon_json(tmp_path):
    rule = {'sequenceNumber': 65000, 'type': 'permit',
            'matchClauses': ['ip address prefix-list POD-FABRIC-OUT'], 'setClauses': []}
    observed = json.dumps({'BGP': {'POD-FABRIC-ALLOC-IN': {'rules': [rule]}}})
    result, _, _ = run_helper(tmp_path, [node(cidrs=[])], program=f'''
fabric_allocation_import_maps >/dev/null
host() {{ printf '%s\\n' '{{"ZEBRA":{{}}}}' '{observed}'; }}
verify_fabric_allocation_import_policy
''')
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('bindings', ['',
    'router bgp 65002 vrf foreign\n neighbor 192.0.2.4 route-map POD-FABRIC-ALLOC-IN in',
    ' neighbor 192.0.2.4 route-map POD-FABRIC-ALLOC-IN in\n neighbor 192.0.2.5 route-map POD-FABRIC-ALLOC-IN in'])
def test_valid_import_rules_without_exact_peer_bindings_cannot_commit(tmp_path, bindings):
    rule = {'sequenceNumber': 65000, 'type': 'permit',
            'matchClauses': ['ip address prefix-list POD-FABRIC-OUT'], 'setClauses': []}
    observed = json.dumps({'BGP': {'POD-FABRIC-ALLOC-IN': {'rules': [rule]}}})
    result, state, _ = run_helper(tmp_path, [node(cidrs=[])],
        configured='router bgp 4200010001\n' + bindings + '\n', program=f'''
fabric_allocation_import_maps >/dev/null
fabric_allocation_import_peers=192.0.2.4
host() {{
  case "$*" in
    *'show route-map '*) printf '%s\\n' '{observed}' ;;
    *'show running-config'*) cat "$TEST_FRR_CONFIG" ;;
    *) return 1 ;;
  esac
}}
verify_fabric_allocation_import_policy
''')
    assert result.returncode != 0 and state is None


def test_exact_default_asn_import_binding_passes_independent_readback(tmp_path):
    rule = {'sequenceNumber': 65000, 'type': 'permit',
            'matchClauses': ['ip address prefix-list POD-FABRIC-OUT'], 'setClauses': []}
    observed = json.dumps({'BGP': {'POD-FABRIC-ALLOC-IN': {'rules': [rule]}}})
    config = ('router bgp 4200010001\n address-family ipv4 unicast\n'
              ' neighbor 192.0.2.4 route-map POD-FABRIC-ALLOC-IN in\n'
              ' neighbor 192.0.2.5 password not-retained-in-metadata\n')
    result, _, _ = run_helper(tmp_path, [node(cidrs=[])], configured=config, program=f'''
fabric_allocation_import_maps >/dev/null
fabric_allocation_import_peers=192.0.2.4
host() {{
  case "$*" in
    *'show route-map '*) printf '%s\\n' '{observed}' ;;
    *'show running-config'*) cat "$TEST_FRR_CONFIG" ;;
    *) return 1 ;;
  esac
}}
verify_fabric_allocation_import_policy
frr_configured_prefixes
''')
    assert result.returncode == 0, result.stderr
    assert 'import-peer 192.0.2.4' in result.stdout
    assert 'not-retained-in-metadata' not in result.stdout


def test_authenticated_helper_mount_and_configuration_before_workload_stages():
    cm = source()
    helper = cm['data']['owned-prefixes.sh']
    assert cm['data']['reconcile.sh'].startswith('ENC[')
    assert cm['metadata']['annotations']['networking.re8ch.com/owned-prefix-helper-sha256'] == hashlib.sha256(helper.encode()).hexdigest()
    subprocess.run(['sh', '-n'], input=helper, text=True, check=True)
    ds = next(d for d in yaml.safe_load_all((ROOT/'clusters/re8ch/resources.yaml').read_text())
              if d and d.get('kind') == 'DaemonSet' and d['metadata']['name'] == cm['metadata']['name'])
    items = next(v for v in ds['spec']['template']['spec']['volumes'] if v['name'] == 'config')['projected']['sources'][0]['configMap']['items']
    assert {'key': 'owned-prefixes.sh', 'path': 'owned-prefixes.sh'} in items
    assert len(ds['spec']['template']['metadata']['annotations']['networking.re8ch.com/reconciler-sha256']) == 64
    contract = yaml.safe_load((ROOT/'contracts/networking-native-kube-system.yaml').read_text())
    assert contract['spec']['lifecycle']['stages'][0] == {'name': 'configuration', 'kinds': ['ConfigMap']}
    assert 'DaemonSet' in contract['spec']['lifecycle']['stages'][1]['kinds']


def test_cilium_object_rollover_on_same_kubernetes_node_migrates_ledger_and_reclaims(tmp_path):
    result, state, _ = run_helper(tmp_path, [node(cidrs=['10.68.1.0/24'], uid='new-cilium-uid')],
                                  ledger(['10.68.12.0/24'], uid='old-cilium-uid'))
    assert result.returncode == 0, result.stderr
    assert 'no network 10.68.12.0/24' in result.stdout
    assert state['sourceUID'] == 'new-cilium-uid' and state['ownerNodeUID'] == 'kube-node-uid'


def test_missing_owner_reference_is_unknown_not_authoritative_empty(tmp_path):
    observed = node(cidrs=[])
    observed['metadata'].pop('ownerReferences')
    previous = ledger(['10.68.12.0/24'])
    result, state, _ = run_helper(tmp_path, [observed], previous, desired='')
    assert result.returncode == 0, result.stderr
    assert result.stdout == '' and state == previous


def test_native_command_mode_stops_failed_batch_before_readback_or_ledger_commit(tmp_path):
    previous = ledger(['10.68.12.0/24'])
    program = '''
host() {
  printf '%s\\n' "$*" >> "$CALLS"
  if [ "$3" = "show running-config" ]; then cat "$TEST_FRR_CONFIG"; return 0; fi
  if [ "$1" = vtysh ] && [ "$2" = -c ] && [ "$3" = 'invalid-command
must-not-execute' ]; then return 17; fi
  return 0
}
printf 'invalid-command\\nmust-not-execute\\n' | apply_owned_frr_batch
'''
    result, state, calls = run_helper(tmp_path, [node(cidrs=['10.68.1.0/24'])], previous,
                                      program=program)
    assert result.returncode != 0 and state == previous
    assert 'vtysh -c invalid-command' in calls
    assert 'show ip route' not in calls and 'show bgp' not in calls


def test_daemon_warning_zero_exit_without_actual_ownership_does_not_commit(tmp_path):
    previous = ledger(['10.68.12.0/24'])
    program = '''
host() {
  printf '%s\\n' "$*" >> "$CALLS"
  case "$3" in
    *'show running-config'*) cat "$TEST_FRR_CONFIG" ;;
    *'show ip route '*) printf '{}\\n' ;;
    *'show bgp '*) printf '{"paths":[]}\\n' ;;
    *) printf '%% daemon rejected ownership change\\n' ;;
  esac
  return 0
}
printf 'configure terminal\\nnetwork rejected\\nend\\n' | apply_owned_frr_batch
'''
    result, state, calls = run_helper(tmp_path, [node(cidrs=['10.68.1.0/24'])], previous,
                                      program=program)
    assert result.returncode != 0 and state == previous
    assert 'FRR ownership readback did not match' in result.stderr
    assert 'show ip route' in calls


def test_successful_native_batch_readback_commits_observed_ownership(tmp_path):
    program = '''
host() {
  printf '%s\\n' "$*" >> "$CALLS"
  case "$3" in
    *'show running-config'*) cat "$TEST_FRR_CONFIG" ;;
    *'show ip route '*) cat "$STATIC" ;;
    *'show bgp '*) cat "$BGP" ;;
    *) printf 'applied\\n' ;;
  esac
}
printf 'configure terminal\\nend\\n' | apply_owned_frr_batch
'''
    result, state, calls = run_helper(tmp_path, [node(cidrs=['10.68.1.0/24'])],
                                      desired='10.68.1.0/24', static=blackhole('10.68.1.0/24'),
                                      bgp={'paths': [{'local': True, 'sourced': True}]}, program=program)
    assert result.returncode == 0, result.stderr
    assert state['prefixes'] == ['10.68.1.0/24']
    assert 'vtysh -c configure terminal\nend' in calls
    assert 'show ip route' in calls and 'show bgp' in calls


def test_retired_origin_remaining_after_zero_exit_cannot_commit(tmp_path):
    previous = ledger(['10.68.12.0/24'])
    program = '''
host() {
  printf '%s\\n' "$*" >> "$CALLS"
  case "$3" in
    *'show ip route '*) printf '{}\\n' ;;
    *'show bgp '*) printf '{"paths":[{"local":true,"sourced":true}]}\\n' ;;
    *) printf 'applied\\n' ;;
  esac
}
printf 'configure terminal\\nend\\n' | apply_owned_frr_batch
'''
    result, state, _ = run_helper(tmp_path, [node(cidrs=[])], previous, desired='', program=program)
    assert result.returncode != 0 and state == previous


def test_rr_transit_sources_include_every_exact_pool_cidr_of_declared_other_members(tmp_path):
    observed = [node(cidrs=['10.68.1.0/24']),
                node('other', ['10.68.9.0/24', '10.68.22.0/24', '10.68.12.0/24']),
                node('not-a-fabric-member', ['10.68.99.0/24'])]
    result, _, _ = run_helper(tmp_path, observed, program='fabric_transit_pod_cidrs\n')
    assert result.returncode == 0, result.stderr
    assert set(result.stdout.splitlines()) == {'10.68.9.0/24', '10.68.22.0/24', '10.68.12.0/24'}
    assert '10.68.1.0/24' not in result.stdout and '10.68.99.0/24' not in result.stdout
    assert '10.64.0.0/12' not in result.stdout and '0.0.0.0/0' not in result.stdout


def test_rr_transit_allowed_ips_preserve_other_owners_and_deduplicate_observed_allocations(tmp_path):
    observed = [node(cidrs=['10.68.1.0/24']), node('other', ['10.68.9.0/24', '10.68.22.0/24'])]
    result, _, _ = run_helper(tmp_path, observed,
                              program='fabric_rr_transit_allowed_ips "192.0.2.1/32,10.68.9.0/24"\n')
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().split(',') == ['192.0.2.1/32', '10.68.9.0/24', '10.68.22.0/24']


def test_rr_transit_empty_allocation_does_not_introduce_a_broad_fallback(tmp_path):
    result, _, _ = run_helper(tmp_path, [node(cidrs=[]), node('other', [])],
                              program='fabric_rr_transit_allowed_ips "192.0.2.1/32"\n')
    assert result.returncode == 0, result.stderr
    assert result.stdout == '192.0.2.1/32\n'


def test_spoke_reassignment_cleans_old_peer_so_later_set_cannot_steal_current_owner(tmp_path):
    observed = [node(cidrs=['10.68.1.0/24']), node('other', ['10.68.22.0/24']), node('old', ['10.68.9.0/24'])]
    program = '''
fabric_spoke_allowed_ips other '192.0.2.2/32' '10.68.22.0/24'
fabric_spoke_allowed_ips old '192.0.2.3/32,10.68.22.0/24,10.68.9.0/24' '10.68.9.0/24'
'''
    result, _, _ = run_helper(tmp_path, observed, program=program, members=['local', 'other', 'old'])
    assert result.returncode == 0, result.stderr
    new_allowed, old_allowed = [line.split(',') for line in result.stdout.splitlines()]
    assert '10.68.22.0/24' in new_allowed and '10.68.22.0/24' not in old_allowed
    assert old_allowed == ['192.0.2.3/32', '10.68.9.0/24']
    # WireGuard has one owner per exact prefix on an interface. Both peer
    # reconciliation orders must now assign the moved prefix to its new owner.
    for order in [('new', 'old'), ('old', 'new')]:
        owners = {}
        for peer in order:
            for prefix in {'new': new_allowed, 'old': old_allowed}[peer]:
                owners[prefix] = peer
        assert owners['10.68.22.0/24'] == 'new'


def test_stale_desired_prefix_cannot_readd_allocation_now_owned_by_another_member(tmp_path):
    observed = [node(cidrs=['10.68.1.0/24']), node('other', ['10.68.22.0/24']), node('old', [])]
    result, _, _ = run_helper(tmp_path, observed, members=['local', 'other', 'old'],
                              program="fabric_spoke_allowed_ips old '192.0.2.3/32' '10.68.22.0/24'\n")
    assert result.returncode == 0, result.stderr
    assert result.stdout == '192.0.2.3/32\n'


def test_spoke_unknown_snapshot_preserves_current_entries_without_reassigning(tmp_path):
    result, _, _ = run_helper(tmp_path, [node(missing=True), node('other', ['10.68.22.0/24'])],
                              program="fabric_spoke_allowed_ips old '192.0.2.3/32,10.68.22.0/24' '10.68.9.0/24'\n")
    assert result.returncode == 0, result.stderr
    assert result.stdout == '192.0.2.3/32,10.68.22.0/24\n'


def test_spoke_pruning_preserves_unassigned_unregistered_and_explicit_relay_sources(tmp_path):
    observed = [node(cidrs=['10.68.1.0/24']), node('other', ['10.68.22.0/24']),
                node('relay', ['10.68.12.0/24']), node('unregistered', ['10.68.99.0/24'])]
    program = "fabric_spoke_allowed_ips other '192.0.2.2/32,10.68.12.0/24,10.68.99.0/24,10.68.88.0/24' '10.68.22.0/24' relay\n"
    result, _, _ = run_helper(tmp_path, observed, members=['local', 'other', 'relay'], program=program)
    assert result.returncode == 0, result.stderr
    assert set(result.stdout.strip().split(',')) == {'192.0.2.2/32', '10.68.12.0/24', '10.68.99.0/24', '10.68.88.0/24', '10.68.22.0/24'}


def test_rr_interconnect_is_aggregate_and_not_filtered_as_a_single_spoke(tmp_path):
    observed = [node(cidrs=['10.68.1.0/24']), node('other', ['10.68.22.0/24']), node('old', ['10.68.9.0/24'])]
    result, _, _ = run_helper(tmp_path, observed, members=['local', 'other', 'old'],
                              program="fabric_rr_transit_allowed_ips '192.0.2.2/32'\n")
    assert result.returncode == 0, result.stderr
    assert set(result.stdout.strip().split(',')) == {'192.0.2.2/32', '10.68.22.0/24', '10.68.9.0/24'}


def test_rr_interconnect_unknown_snapshot_does_not_append_or_reassign_sources(tmp_path):
    observed = [node(missing=True), node('other', ['10.68.22.0/24'])]
    result, _, _ = run_helper(tmp_path, observed,
                              program="fabric_rr_transit_allowed_ips '192.0.2.2/32,10.68.9.0/24'\n")
    assert result.returncode == 0, result.stderr
    assert result.stdout == '192.0.2.2/32,10.68.9.0/24\n'


def snapshot_hash(tmp_path, observed):
    tmp_path.mkdir()
    result, _, _ = run_helper(tmp_path, observed, program='fabric_allocation_snapshot_hash\n')
    assert result.returncode == 0, result.stderr
    value = result.stdout.strip()
    assert len(value) == 64 and all(c in '0123456789abcdef' for c in value)
    return value


def test_refresh_hash_distinguishes_missing_allocations_from_authoritative_empty(tmp_path):
    missing = node(missing=True)
    empty = node(cidrs=[])
    assert snapshot_hash(tmp_path/'unknown', [missing]) != snapshot_hash(tmp_path/'empty', [empty])


def test_refresh_hash_tracks_cilium_uid_and_kubernetes_node_owner_uid_rollovers(tmp_path):
    import copy
    original = node(cidrs=['10.68.1.0/24'])
    new_cilium = copy.deepcopy(original)
    new_cilium['metadata']['uid'] = 'recreated-cilium-uid'
    new_node = copy.deepcopy(original)
    new_node['metadata']['ownerReferences'][0]['uid'] = 'different-kube-node-uid'
    old = snapshot_hash(tmp_path/'old', [original])
    assert old != snapshot_hash(tmp_path/'cilium', [new_cilium])
    assert old != snapshot_hash(tmp_path/'node', [new_node])


def test_refresh_hash_ignores_resource_version_status_and_allocation_order_heartbeats(tmp_path):
    import copy
    original = node(cidrs=['10.68.22.0/24', '10.68.9.0/24'])
    original['spec']['ipam']['pools']['allocated'].append({'pool': 'second', 'cidrs': ['10.69.1.0/24']})
    heartbeat = copy.deepcopy(original)
    heartbeat['metadata']['resourceVersion'] = '9999'
    heartbeat['status'] = {'heartbeat': 'updated'}
    heartbeat['spec']['ipam']['pools']['allocated'][0]['cidrs'].reverse()
    heartbeat['spec']['ipam']['pools']['allocated'].reverse()
    assert snapshot_hash(tmp_path/'old', [original]) == snapshot_hash(tmp_path/'new', [heartbeat])


def test_missing_pool_cidrs_remains_unknown_and_transition_to_empty_changes_refresh_hash(tmp_path):
    import copy
    partial = node(cidrs=[])
    partial['spec']['ipam']['pools']['allocated'] = [{'pool': 'apps'}]
    complete = copy.deepcopy(partial)
    complete['spec']['ipam']['pools']['allocated'][0]['cidrs'] = []
    result, state, _ = run_helper(tmp_path, [partial], ledger(['10.68.12.0/24']), desired='')
    assert result.returncode == 0, result.stderr
    assert result.stdout == '' and state == ledger(['10.68.12.0/24'])
    assert snapshot_hash(tmp_path/'partial', [partial]) != snapshot_hash(tmp_path/'complete', [complete])


def test_absent_retirement_does_not_emit_real_frr_noop_errors_or_block_replay(tmp_path):
    previous = ledger(['10.68.12.0/24'])
    program = '''
host() {
  printf '%s\\n' "$*" >> "$CALLS"
  case "$3" in
    *'show running-config'*) cat "$TEST_FRR_CONFIG" ;;
    *'show ip route '*) printf '{}\\n' ;;
    *'show bgp '*) printf '{"paths":[]}\\n' ;;
    *'no ip route '*|*'no network '*)
      printf '%% Refusing to remove a non-existent route\\n%% Can\\047t find static route specified\\n' >&2
      return 1 ;;
    *) printf 'applied\\n' ;;
  esac
}
retirement="$(retired_prefix_routes; retired_prefix_networks)"
printf 'configure terminal\\n%s\\nend\\n' "$retirement" | apply_owned_frr_batch
'''
    result, state, calls = run_helper(tmp_path, [node(cidrs=[])], previous, desired='',
                                      configured='router bgp 4200010001\n address-family ipv4 unicast\n', program=program)
    assert result.returncode == 0, result.stderr
    assert state['prefixes'] == []
    assert 'no ip route' not in calls and 'no network' not in calls
    assert 'non-existent route' not in result.stderr and 'static route specified' not in result.stderr


def test_partially_removed_route_replays_only_remaining_configured_network(tmp_path):
    program = '''
host() {
  printf '%s\\n' "$*" >> "$CALLS"
  case "$3" in
    *'show running-config'*) cat "$TEST_FRR_CONFIG" ;;
    *'show ip route '*) printf '{}\\n' ;;
    *'show bgp '*) printf '{"paths":[]}\\n' ;;
    *'no ip route '*) printf '%% Refusing to remove a non-existent route\\n' >&2; return 1 ;;
    *'no network 10.68.12.0/24'*)
      grep -v '^  network 10.68.12.0/24$' "$TEST_FRR_CONFIG" > "$TEST_FRR_CONFIG.next"
      mv "$TEST_FRR_CONFIG.next" "$TEST_FRR_CONFIG" ;;
    *) : ;;
  esac
}
retirement="$(retired_prefix_routes; retired_prefix_networks)"
printf 'configure terminal\\n%s\\nend\\n' "$retirement" | apply_owned_frr_batch
'''
    result, state, calls = run_helper(tmp_path, [node(cidrs=[])], ledger(['10.68.12.0/24']), desired='',
                                      configured='router bgp 4200010001\n address-family ipv4 unicast\n  network 10.68.12.0/24\n', program=program)
    assert result.returncode == 0, result.stderr
    assert state['prefixes'] == []
    assert 'no network 10.68.12.0/24' in calls and 'no ip route' not in calls


def test_retirement_never_touches_other_default_asn_or_vrf_static_configuration(tmp_path):
    result, state, _ = run_helper(tmp_path, [node(cidrs=[])], ledger(['10.68.12.0/24']), desired='',
                                  configured='ip route 10.68.12.0/24 Null0 254\nrouter bgp 4200019999\n  network 10.68.12.0/24\n')
    assert result.returncode != 0 and result.stdout == '' and state == ledger(['10.68.12.0/24'])
    nested = tmp_path/'vrf'
    nested.mkdir()
    configured = '''vrf other
 ip route 10.68.12.0/24 Null0 254
exit-vrf
ip route 10.68.12.0/24 Null0 10
router bgp 4200010001
 address-family ipv4 unicast
 exit-address-family
router bgp 4200010001 vrf other
 address-family ipv4 unicast
  network 10.68.12.0/24
'''
    result, _, _ = run_helper(nested, [node(cidrs=[])], ledger(['10.68.12.0/24']), desired='', configured=configured)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ''


def test_config_metadata_reader_never_exports_neighbour_credentials(tmp_path):
    configured = '''ip route 10.68.12.0/24 Null0 254
router bgp 4200010001
 neighbor 192.0.2.2 password synthetic-sensitive-do-not-export
 address-family ipv4 unicast
  network 10.68.12.0/24
'''
    result, _, _ = run_helper(tmp_path, [node(cidrs=[])], desired='', configured=configured,
                              program='frr_configured_prefixes\n')
    assert result.returncode == 0, result.stderr
    assert set(result.stdout.splitlines()) == {'route 10.68.12.0/24', 'default-asn 4200010001', 'network 10.68.12.0/24'}
    assert 'synthetic-sensitive' not in result.stdout and 'password' not in result.stdout


def test_inactive_retired_network_configuration_must_be_removed_before_ledger_commit(tmp_path):
    program = '''
host() {
  printf '%s\\n' "$*" >> "$CALLS"
  case "$3" in
    *'show running-config'*) cat "$TEST_FRR_CONFIG" ;;
    *'show ip route '*) printf '{}\\n' ;;
    *'show bgp '*) printf '{"paths":[]}\\n' ;;
    *) printf 'applied\\n' ;;
  esac
}
printf 'configure terminal\\nend\\n' | apply_owned_frr_batch
'''
    previous = ledger(['10.68.12.0/24'])
    result, state, _ = run_helper(tmp_path, [node(cidrs=[])], previous, desired='',
                                  configured='router bgp 4200010001\n address-family ipv4 unicast\n  network 10.68.12.0/24\n', program=program)
    assert result.returncode != 0 and state == previous


@pytest.mark.parametrize('refresh_failure', [False, True])
def test_only_verified_import_peers_receive_soft_inbound_refresh_before_commit(tmp_path, refresh_failure):
    program = '''
fabric_allocation_import_ready=true
fabric_allocation_import_peers='192.0.2.4
192.0.2.5'
verify_owned_prefix_reconciliation() { :; }
host() {
  printf '%s\\n' "$*" >> "$CALLS"
  case "$*" in *'clear bgp 192.0.2.5 soft in'*) return FAILURE ;; esac
}
printf 'neighbor 192.0.2.4 route-map POD-FABRIC-ALLOC-IN in\\nneighbor 192.0.2.5 route-map POD-FABRIC-ALLOC-IN in\\n' | apply_owned_frr_batch
'''.replace('FAILURE', '1' if refresh_failure else '0')
    result, state, calls = run_helper(tmp_path, [node(cidrs=[])], desired='', program=program)
    assert (result.returncode != 0) == refresh_failure
    assert (state is None) == refresh_failure
    refreshes = [line for line in calls.splitlines() if 'clear bgp' in line]
    assert refreshes == ['vtysh -c clear bgp 192.0.2.4 soft in', 'vtysh -c clear bgp 192.0.2.5 soft in']


@pytest.mark.parametrize('already_exists', [False, True])
def test_aspath_bootstrap_deletes_only_positively_existing_owned_list(tmp_path, already_exists):
    name = 'POD-FABRIC-ALLOC-AS-65001'
    config = ('bgp as-path access-list PROVIDER seq 5 permit .*\n'
              + (f'bgp as-path access-list {name} seq 5 permit _65001$\n' if already_exists else '')
              + 'router bgp 4200010001\n')
    result, _, calls = run_helper(tmp_path, [node(cidrs=['10.68.1.0/24'])],
                                  configured=config, program='fabric_allocation_import_maps\n')
    assert result.returncode == 0, result.stderr
    assert (f'no bgp as-path access-list {name}\n' in result.stdout) == already_exists
    assert f'bgp as-path access-list {name} seq 5 permit _65001$' in result.stdout
    assert 'PROVIDER' not in result.stdout
    assert 'show running-config' in calls


def test_import_bootstrap_config_read_failure_emits_no_destructive_commands(tmp_path):
    result, state, _ = run_helper(tmp_path, [node(cidrs=['10.68.1.0/24'])],
        program='host() { return 1; }\nfabric_allocation_import_maps\n')
    assert result.returncode != 0 and not result.stdout and state is None
