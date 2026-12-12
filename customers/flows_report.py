#!/usr/bin/env python3
"""Read the in-cluster flow summary and reduce it to the public allowlist.

The collector (customers/access/flows) already drops pods, namespaces, nodes
and full IPs; this re-validates every field against an allowlist, maps node
regions to the customer's declared city-level sites, and caps size.
"""
import ipaddress, json, re, subprocess, sys

KINDS = {'dns', 'http', 'https', 'control', 'db', 'cache', 'health', 'tunnel', 'telemetry', 'mail', 'tcp', 'udp', 'icmp'}
TIME = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,3})?Z$')
MAX = 600


def summarize(customer, raw):
    region_site = {r: s['id'] for s in customer['flows']['sites'] for r in s['regions']}
    events = []
    for e in (raw.get('events') or [])[:5000]:
        if not isinstance(e, dict) or not TIME.match(str(e.get('t', ''))) or e.get('k') not in KINDS:
            continue
        to = region_site.get(e.get('to'))
        if not to:
            continue
        out = {'t': e['t'], 'k': e['k'], 'to': to}
        if e.get('f'):
            src = region_site.get(e['f'])
            if not src or src == to:
                continue
            out['f'] = src
        elif e.get('ext'):
            try:
                net = ipaddress.ip_network(e['ext'])
            except ValueError:
                continue
            if net.version != 4 or net.prefixlen != 24 or not net.network_address.is_global:
                continue
            out['ext'] = str(net)
            if e.get('d') in ('in', 'out'):
                out['d'] = e['d']
            if isinstance(e.get('cc'), str) and re.fullmatch(r'[A-Z]{2}', e['cc']):
                out['cc'] = e['cc']
        else:
            continue
        events.append(out)
    return {'schema': 'pillars-network-flows-v1', 'customer': customer['id'],
            'generatedAt': raw.get('generatedAt'), 'events': events[-MAX:]}


def collect(customer_id):
    customers = json.load(open('customers/customers.json'))['customers']
    customer = next(c for c in customers if c['id'] == customer_id)
    data = subprocess.run(['kubectl', 'get', 'configmap/pillars-network-flows', '-n', 'kube-system',
                           '-o', 'jsonpath={.data.flows\\.json}'], check=True, capture_output=True, text=True).stdout
    return summarize(customer, json.loads(data or '{}'))


if __name__ == '__main__':
    if sys.argv[1:2] == ['collect']:
        json.dump(collect(sys.argv[2]), sys.stdout, separators=(',', ':'))
