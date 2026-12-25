#!/usr/bin/env python3
"""In-cluster Hubble flow sampler for the public network view.

Runs inside the customer's cluster (CronJob). Reads recent flows from the
local hubble-relay, keeps only cross-site traffic and traffic entering from
outside the cluster, and writes a small anonymised summary into the
ConfigMap kube-system/pillars-network-flows. Raw flows never leave the pod.

Published per event: time, request kind, source site (or external /24 and
country), destination site. No pod, namespace, node name or full IP.
"""
import ipaddress, json, os, subprocess, sys, time, urllib.request, gzip, datetime as dt

NS = 'kube-system'
CM = 'pillars-network-flows'
REGION_LABEL = 'topology.kubernetes.io/region'
MAX_EVENTS = int(os.environ.get('MAX_EVENTS', '600'))
PORTS = {53: 'dns', 443: 'https', 80: 'http', 6443: 'control', 10250: 'control', 5432: 'db', 6379: 'cache',
         4240: 'health', 8472: 'tunnel', 4244: 'telemetry', 9100: 'telemetry', 25: 'mail', 465: 'mail', 587: 'mail', 993: 'mail'}
SA = '/var/run/secrets/kubernetes.io/serviceaccount'
API = f"https://{os.environ['KUBERNETES_SERVICE_HOST']}:{os.environ['KUBERNETES_SERVICE_PORT']}"


def kube(method, path, body=None):
    import ssl
    ctx = ssl.create_default_context(cafile=f'{SA}/ca.crt')
    req = urllib.request.Request(API + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={'Authorization': 'Bearer ' + open(f'{SA}/token').read().strip(),
                                          'Content-Type': 'application/merge-patch+json' if method == 'PATCH' else 'application/json'})
    with urllib.request.urlopen(req, context=ctx, timeout=30) as resp:
        return json.load(resp)


def topology():
    nodes = {n['metadata']['name']: n['metadata'].get('labels', {}).get(REGION_LABEL) for n in kube('GET', '/api/v1/nodes')['items']}
    owners = []  # (network, node)
    for cn in kube('GET', '/apis/cilium.io/v2/ciliumnodes')['items']:
        name = cn['metadata']['name']
        ipam = cn.get('spec', {}).get('ipam', {})
        cidrs = list(ipam.get('podCIDRs') or [])
        for pool in (ipam.get('pools') or {}).get('allocated') or []:  # multi-pool IPAM
            cidrs += pool.get('cidrs') or []
        for cidr in cidrs:
            owners.append((ipaddress.ip_network(cidr), name))
        for addr in cn.get('spec', {}).get('addresses', []) or []:
            try:
                owners.append((ipaddress.ip_network(addr['ip']), name))
            except (KeyError, ValueError):
                pass
    return nodes, owners


def kind(flow):
    l7 = flow.get('l7') or {}
    if l7.get('dns'):
        return 'dns'
    if l7.get('http'):
        return 'http'
    l4 = flow.get('l4') or {}
    ports = l4.get('TCP') or l4.get('UDP') or {}
    port = ports.get('source_port' if flow.get('is_reply') else 'destination_port')
    return PORTS.get(port, 'tcp' if l4.get('TCP') else 'udp' if l4.get('UDP') else 'icmp')


def country_reader():
    try:
        import maxminddb
    except ImportError:
        return None
    month = dt.date.today().strftime('%Y-%m')
    path = '/tmp/dbip-country.mmdb'
    try:
        with urllib.request.urlopen(urllib.request.Request(
                f'https://download.db-ip.com/free/dbip-country-lite-{month}.mmdb.gz', headers={'User-Agent': 'pillars-network-flows/1'}), timeout=60) as resp:
            open(path, 'wb').write(gzip.decompress(resp.read()))
        return maxminddb.open_database(path)
    except Exception as error:  # geo is best effort; events still publish without it
        print(f'geo unavailable: {error}', file=sys.stderr)
        return None


def main():
    nodes, owners = topology()

    def site(ip):
        try:
            addr = ipaddress.ip_address(ip)
        except (TypeError, ValueError):
            return None, None
        for net, node in owners:
            if addr in net:
                return nodes.get(node), addr
        return None, addr

    since = os.environ.get('SINCE', '10m')
    geo = country_reader()
    events = []
    # Stream line by line: buffering 20k JSON flows at once OOM-killed the pod.
    proc = subprocess.Popen(['hubble', 'observe', '--server', os.environ.get('HUBBLE_SERVER', 'hubble-relay.kube-system.svc:80'),
                             '--since', since, '--last', os.environ.get('LAST', '8000'), '-o', 'json'],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    # The relay can stall on an unreachable node; stop reading after a bounded time and keep what arrived.
    import threading
    stopper = threading.Timer(float(os.environ.get('READ_SECONDS', '150')), proc.kill)
    stopper.daemon = True
    stopper.start()
    for line in proc.stdout:
        try:
            flow = json.loads(line)['flow']
        except (ValueError, KeyError):
            continue
        ip = flow.get('IP') or {}
        src_site, src = site(ip.get('source'))
        dst_site, dst = site(ip.get('destination'))
        if not flow.get('time'):
            continue
        event = {'t': flow['time'][:23] + 'Z', 'k': kind(flow), 'v': flow.get('verdict', '')[:1]}
        if src_site and dst_site:
            if src_site == dst_site:
                continue
            event.update(f=src_site, to=dst_site)
        else:
            # Site <-> internet. Public ingress is proxied by the gateway, so client
            # addresses rarely reach L3; record the remote /24 and who opened it.
            local, world = (dst_site, src) if dst_site else (src_site, dst)
            if not local or world is None or not world.is_global or world.version != 4:
                continue
            reply = bool(flow.get('is_reply'))
            opened_by_remote = (world is src) != reply
            event.update(to=local, ext=str(ipaddress.ip_network(f'{world}/24', strict=False)), d='in' if opened_by_remote else 'out')
            if geo:
                rec = geo.get(str(world)) or {}
                event['cc'] = (rec.get('country') or {}).get('iso_code')
        events.append(event)
    events.sort(key=lambda e: e['t'])
    if len(events) > MAX_EVENTS:  # even sample keeps the time spread
        step = len(events) / MAX_EVENTS
        events = [events[int(i * step)] for i in range(MAX_EVENTS)]
    doc = {'schema': 'pillars-network-flows-v1', 'generatedAt': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
           'window': since, 'events': events}
    kube('PATCH', f'/api/v1/namespaces/{NS}/configmaps/{CM}', {'data': {'flows.json': json.dumps(doc, separators=(',', ':'))}})
    print(f'{len(events)} events written')


if __name__ == '__main__':
    main()
