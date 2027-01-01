#!/usr/bin/env python3
"""Follow the cluster's own Hubble relay and publish packets as they happen.

Every second: how many packets each site-to-site route delivered, a few of them
with their exact time, and the steps of single requests (see Steps). Pods,
namespaces, node names, ports, headers and full addresses stay in this process;
a node is published as "cn-hunan-home-1". A second in which Hubble could not be read is reported as such,
so the site can tell "quiet" from "not watching".
"""
import collections
import datetime as dt
import functools
import http.client
import ipaddress
import json
import os
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

import collector

PUBLISH_URL = os.environ.get('PUBLISH_URL', 'http://pillars-live-hub.re8ch-default.svc.cluster.local:8080/api/public/live/publish')
TOKEN = os.environ.get('TOKEN_FILE', '/identity/token')
INTERVAL = float(os.environ.get('INTERVAL', '1'))
MAX_STEPS = 20           # of each kind of finished request per second
MAX_EVENTS = 60          # per second, evenly spaced, for the moving dots
STALL = 30               # seconds without a line before Hubble is restarted
TOPOLOGY_TTL = 300
# One packet is traced many times: on every node it crosses, at several points.
# Each is counted once, where it arrives:
#   to a pod         TO_ENDPOINT on the pod's node
#   to a node        FROM_NETWORK on that node (not seen on nodes whose tunnel
#                    device Cilium does not attach to, so this can undercount)
#   from the world   FROM_NETWORK, to the world TO_NETWORK, on the node itself
# Reading events from a node costs that node upload. Where that is metered, leave
# the node out of WATCH: packets to it are then counted where they leave, TO_STACK
# for a pod and TO_NETWORK for a node, and its own internet traffic is not seen.
WATCH = set(os.environ.get('WATCH_NODES', '').split())  # empty: every node
POINTS = {'TO_ENDPOINT': 0, 'TO_STACK': 3, 'FROM_NETWORK': 10, 'TO_NETWORK': 11}
# Gateway headers can hold credentials. Steps.gateway reads two of them by name.
FIELDS = ('time,verdict,IP,l4,node_name,trace_observation_point,is_reply,'
          'l7.type,l7.latency_ns,l7.http.code,l7.http.headers')
HUBBLE = ['hubble', 'observe', '--server', os.environ.get('HUBBLE_SERVER', 'hubble-relay.kube-system.svc:80'),
          '--follow', '--field-mask', FIELDS, '-o', 'json']
PORTS = {**collector.PORTS, 10443: 'https', 4317: 'telemetry', 4318: 'telemetry', 8429: 'telemetry', 8480: 'telemetry', 9964: 'telemetry'}


# What a machine is, from the label its owner put on it; anything else is rented.
KIND_LABEL = os.environ.get('KIND_LABEL', 'scheduling.re8ch.com/environment')
NODE_KINDS = {'workstation': 'home', 'datacenter': 'server'}
WEB = {80, 443, 10443}   # the ports behind which the gateway listens


class Sites:
    def __init__(self):
        self.refresh()

    def refresh(self):
        self.nodes, owners = collector.topology()
        owners = [(net, node) for net, node in owners if net.version == 4]
        # Public addresses of our own nodes carry the tunnels between sites;
        # what travels inside those is already counted.
        self.own = {net.network_address for net, _ in owners if net.is_global}
        self.owners = sorted(((n, o) for n, o in owners if n.is_private), key=lambda x: x[0].prefixlen)
        self.hosts = {n.network_address for n, _ in self.owners if n.prefixlen == 32}
        self.names, self.machines = {}, []
        seen = collections.Counter()
        for item in sorted(collector.kube('GET', '/api/v1/nodes')['items'], key=lambda n: n['metadata']['name']):
            name, site = item['metadata']['name'], self.nodes.get(item['metadata']['name'])
            if not site:
                continue
            kind = NODE_KINDS.get(item['metadata'].get('labels', {}).get(KIND_LABEL), 'cloud')
            seen[site, kind] += 1
            self.names[name] = f'{site}-{kind}-{seen[site, kind]}'
            up = any(c['type'] == 'Ready' and c['status'] == 'True' for c in item.get('status', {}).get('conditions', []))
            self.machines.append({'id': self.names[name], 'site': site, 'kind': kind, 'up': up})
        self.homes = {name for name, alias in self.names.items() if '-home-' in alias}
        self.at = time.monotonic()
        self.lookup = functools.lru_cache(maxsize=65536)(self._lookup)

    def _lookup(self, ip):
        """(address, owning node, site); the last two are None outside the cluster."""
        try:
            addr = ipaddress.ip_address(ip)
        except (TypeError, ValueError):
            return None, None, None
        for net, node in self.owners:
            if addr in net:
                return addr, node, self.nodes.get(node)
        return addr, None, None

    def world(self, addr):
        return addr.version == 4 and addr.is_global and addr not in self.own

    def watched(self, node):
        return not WATCH or node in WATCH

    def filters(self):
        """Hubble allowlist, applied on each node: a busy node sees 20,000 flows a
        second and nearly all of them never leave it."""
        def at(point, **rest):
            where = {'node_name': sorted(WATCH)} if WATCH else {}
            return {'event_type': [{'type': 4, 'match_sub_type': True, 'sub_type': POINTS[point]}], **where, **rest}

        nets = collections.defaultdict(lambda: ([], []))  # node: its pods, its own addresses
        for net, node in self.owners:
            if self.nodes.get(node):
                nets[node][net.prefixlen == 32].append(str(net))
        out = []

        def add(point, source, destination, **rest):
            if source and destination:
                out.append(at(point, source_ip=source, destination_ip=destination, **rest))

        def of(nodes, *kinds):
            return [net for node in nodes for kind in kinds for net in nets[node][kind]]

        for node in sorted(nets):
            others = sorted(set(nets) - {node})
            if self.watched(node):
                here = {'node_name': [node]}
                add('TO_ENDPOINT', of(others, 0, 1), nets[node][0], **here)
                add('FROM_NETWORK', of(others, 0, 1), nets[node][1], **here)
                if node in self.homes:  # where a request of a home machine starts
                    add('TO_STACK', nets[node][0], of(others, 0, 1), tcp_flags=[{'SYN': True}], **here)
        unwatched = [node for node in sorted(nets) if not self.watched(node)]
        watched = [node for node in sorted(nets) if self.watched(node)]
        add('TO_STACK', of(watched, 0), of(unwatched, 0))
        add('TO_NETWORK', of(watched, 1), of(unwatched, 1, 0))
        out.append({'event_type': [{'type': 129}], **({'node_name': sorted(WATCH)} if WATCH else {})})
        for point, side in (('FROM_NETWORK', 'source'), ('TO_NETWORK', 'destination')):
            label = {f'{side}_label': ['reserved:world']}
            out.append(at(point, protocol=['tcp'], **label))
            # Other UDP to the internet is mostly the tunnels themselves.
            out.append(at(point, protocol=['udp'], **{f'{side}_port': ['53', '443']}, **label))
        return out


def service(flow):
    """(kind, True when the destination is the serving side)."""
    l4 = flow.get('l4') or {}
    proto = next(iter(l4), '')
    ports = l4.get(proto) or {}
    src, dst = ports.get('source_port'), ports.get('destination_port')
    if not src or not dst:
        return ('icmp' if proto.startswith('ICMP') else 'udp' if proto == 'UDP' else 'tcp'), True
    if 'is_reply' in flow and flow['is_reply'] is not None:
        to_server = not flow['is_reply']
    elif (src in PORTS) != (dst in PORTS):
        to_server = dst in PORTS
    else:
        to_server = dst < src
    return PORTS.get(dst if to_server else src, 'udp' if proto == 'UDP' else 'tcp'), to_server


def packet(flow, sites, country=lambda ip: None):
    """The public view of one trace event, or None when it must not be counted."""
    point = flow.get('trace_observation_point')
    if not flow.get('time') or flow.get('verdict') not in ('FORWARDED', None):
        return None
    ip = flow.get('IP') or {}
    src, src_node, src_site = sites.lookup(ip.get('source'))
    dst, dst_node, dst_site = sites.lookup(ip.get('destination'))
    if src is None or dst is None:
        return None
    here = (flow.get('node_name') or '').rsplit('/', 1)[-1]  # "cluster/node"
    kind, to_server = service(flow)
    base = {'t': flow['time'][:23].rstrip('Z') + 'Z', 'k': kind}
    if src_site and dst_site:
        # A node also forwards packets for others: only the owner counts them.
        if sites.watched(dst_node):
            node, points = dst_node, ('TO_ENDPOINT', 'FROM_NETWORK')
        else:
            node, points = src_node, ('TO_NETWORK' if src in sites.hosts else 'TO_STACK',)
        if src_node == dst_node or here != node or point not in points:
            return None
        ends = {'a': sites.names[src_node], 'b': sites.names[dst_node]}
        return {**base, **ends} if src_site == dst_site else {**base, 'f': src_site, 'to': dst_site, **ends}
    incoming = sites.world(src)
    if incoming == sites.world(dst):
        return None
    world, local, owner = (src, dst, dst_node) if incoming else (dst, src, src_node)
    site = sites.nodes.get(here)
    # The local end is a pod or the node, whose LAN address nobody else owns.
    if not site or owner not in (here, None) or not local.is_private or point != ('FROM_NETWORK' if incoming else 'TO_NETWORK'):
        return None
    out = {**base, 'to': site, 'd': 'in' if incoming == to_server else 'out',
           'ext': str(ipaddress.ip_network(f'{world}/24', strict=False))}
    cc = country(str(world))
    if cc:
        out['cc'] = cc
    return out


class Steps:
    """Follows single requests through the points where this cluster can see them.

    trips   a home machine opens a connection to another machine, and the answer
            comes back. Both ends of `ms` are read on the home machine's clock.
            `got`: the other machine recorded the same packet.
    doors   somebody on the internet knocks: at the web entry or at another port,
            and what the machine said. `none` means no answer was recorded.
    served  a request in the gateway, the machine that handled it, and the result.

    A knock and a request in the gateway are two observations. Nothing in the
    records ties them together, so nothing here claims it.
    """
    WAIT = 3      # seconds an answer may take
    KEEP = 60     # repeated knocks of one connection are one knock
    MOST = 20000  # open entries per kind

    def __init__(self, sites, country=lambda ip: None):
        self.sites, self.country = sites, country
        self.trips, self.doors, self.served = {}, {}, {}
        self.lock = threading.Lock()

    @staticmethod
    def seconds(stamp):
        whole, _, rest = stamp.rstrip('Z').partition('.')
        return dt.datetime.strptime(whole + '+0000', '%Y-%m-%dT%H:%M:%S%z').timestamp() + float('0.' + (rest or '0'))

    def origin(self, addr):
        cc = self.country(str(addr))
        return {'ext': str(ipaddress.ip_network(f'{addr}/24', strict=False)), **({'cc': cc} if cc else {})}

    def add(self, flow):
        if not flow.get('time'):
            return
        with self.lock:
            # The field mask leaves an empty l7 on flows that have none.
            if (flow.get('l7') or {}).get('type') in ('REQUEST', 'RESPONSE'):
                self.gateway(flow)
            elif 'TCP' in (flow.get('l4') or {}) and flow.get('verdict') in ('FORWARDED', None):
                self.tcp(flow)

    def tcp(self, flow):
        tcp, ip = flow['l4']['TCP'], flow.get('IP') or {}
        flags = tcp.get('flags') or {}
        syn, ack, rst = (bool(flags.get(f)) for f in ('SYN', 'ACK', 'RST'))
        if not syn and not rst:
            return
        src, src_node, _ = self.sites.lookup(ip.get('source'))
        dst, dst_node, _ = self.sites.lookup(ip.get('destination'))
        if src is None or dst is None:
            return
        here = (flow.get('node_name') or '').rsplit('/', 1)[-1]
        point, now = flow.get('trace_observation_point'), time.monotonic()
        key = (src, tcp.get('source_port'), dst, tcp.get('destination_port'))
        back = (key[2], key[3], key[0], key[1])
        names = self.sites.names
        if src_node in names and dst_node in names:
            if src_node == dst_node:
                return
            if syn and not ack:
                if point == 'TO_STACK' and here == src_node and src_node in self.sites.homes:
                    if len(self.trips) < self.MOST:
                        got = key in self.trips and self.trips[key]['got']
                        self.trips[key] = {'at': now, 'sent': self.seconds(flow['time']), 'got': got, 't': flow['time'], 'f': names[src_node], 'to': names[dst_node], 'k': service(flow)[0]}
                elif here == dst_node and point in ('TO_ENDPOINT', 'FROM_NETWORK') and src_node in self.sites.homes:
                    # Two machines, two streams: this record may come first.
                    if key in self.trips:
                        self.trips[key]['got'] = True
                    elif len(self.trips) < self.MOST:
                        self.trips[key] = {'at': now, 'got': True}
            elif syn and here == dst_node and point == 'TO_ENDPOINT' and 'sent' in self.trips.get(back, {}):
                self.trips[back].setdefault('ms', (self.seconds(flow['time']) - self.trips[back]['sent']) * 1000)
        elif here in names and point == 'FROM_NETWORK' and syn and not ack and self.sites.world(src) and dst.is_private and dst_node in (here, None):
            if key not in self.doors and len(self.doors) < self.MOST:
                self.doors[key] = {'at': now, 't': flow['time'], 'to': names[here], 'p': 'web' if key[3] in WEB else 'other', **self.origin(src)}
        elif point == 'TO_NETWORK' and back in self.doors and (rst or ack):
            self.doors[back].setdefault('r', 'no' if rst else 'ok')

    def gateway(self, flow):
        l7 = flow['l7']
        headers = {h.get('key', '').lower(): h.get('value', '') for h in (l7.get('http') or {}).get('headers') or []
                   if h.get('key', '').lower() in ('x-request-id', 'x-forwarded-for')}
        rid, now = headers.get('x-request-id'), time.monotonic()
        if not rid:
            return
        if l7.get('type') == 'REQUEST':
            addr = self.sites.lookup(headers.get('x-forwarded-for', '').split(',')[0].strip())[0]
            if len(self.served) < self.MOST:
                self.served.setdefault(rid, {'at': now, **(self.origin(addr) if addr and self.sites.world(addr) else {})})
        elif l7.get('type') == 'RESPONSE' and rid in self.served:
            node = self.sites.lookup((flow.get('IP') or {}).get('source'))[1]
            here = (flow.get('node_name') or '').rsplit('/', 1)[-1]
            code = (l7.get('http') or {}).get('code')
            if node in self.sites.names and here in self.sites.names and code:
                self.served[rid].update(t=flow['time'], f=self.sites.names[here], to=self.sites.names[node], code=code, ms=int(l7.get('latency_ns') or 0) / 1e6)

    def take(self):
        """What is finished since the last call; the rest stays open."""
        now, out = time.monotonic(), {}
        with self.lock:
            for name, done, keep in (('trips', 'ms', 0), ('doors', 'r', self.KEEP), ('served', 'code', 0)):
                table, out[name] = getattr(self, name), []
                for key, x in list(table.items()):
                    age = now - x['at']
                    if not x.get('sent_out'):
                        late = age > self.WAIT * (1 if name == 'doors' else 10)
                        # A moment for the other machine's record of the same packet.
                        if (done in x and (name != 'trips' or age > 1)) or late:
                            x['sent_out'] = True
                            if name == 'doors':
                                x.setdefault('r', 'none')
                            if done in x and x.get('ms', 0) >= 0:
                                out[name].append({k: round(v, 2) if k == 'ms' else v[:23].rstrip('Z') + 'Z' if k == 't' else v
                                                  for k, v in x.items() if k not in ('at', 'sent', 'sent_out')})
                    if x.get('sent_out') and age > keep:
                        del table[key]
        return out


def thin(items, most):
    return items if len(items) <= most else [items[i * len(items) // most] for i in range(most)]


class Window:
    """Counts everything, keeps an even sample of at most MAX_EVENTS packets."""

    def __init__(self, steps=None):
        self.steps = steps
        self.lock = threading.Lock()
        self.ok = False
        self.lost = 0
        self._reset()

    def _reset(self):
        self.routes = collections.Counter()
        self.links = collections.Counter()
        self.events = []
        self.step = 1
        self.seen = 0
        self.since = time.monotonic()

    def add(self, p):
        with self.lock:
            if 'a' in p:
                p = dict(p)
                self.links[p.pop('a'), p.pop('b')] += 1
                if 'to' not in p:
                    return  # inside one site: between its machines only
            self.routes[tuple((key, p[key]) for key in ('f', 'd', 'cc', 'to', 'k') if key in p)] += 1
            if self.seen % self.step == 0:
                self.events.append(p)
                if len(self.events) > MAX_EVENTS:
                    self.events = self.events[::2]
                    self.step *= 2
            self.seen += 1

    def take(self):
        with self.lock:
            batch = {'ok': self.ok, 'ms': round((time.monotonic() - self.since) * 1000), 'lost': self.lost,
                     'routes': [{**dict(route), 'n': n} for route, n in self.routes.most_common(400)], 'events': self.events}
            batch['links'] = [{'f': f, 'to': to, 'n': n} for (f, to), n in self.links.items()]
            self.lost = 0
            self._reset()
        if self.steps:
            done = self.steps.take()
            batch['nodes'] = self.steps.sites.machines
            doors = collections.Counter((x['p'], x['r']) for x in done['doors'])
            served = collections.Counter((x['to'], x['code']) for x in done['served'])
            batch['doors'] = {'n': [{'p': p, 'r': r, 'n': n} for (p, r), n in doors.items()], 'events': thin(done['doors'], MAX_STEPS)}
            batch['served'] = {'n': [{'to': to, 'code': c, 'n': n} for (to, c), n in served.items()], 'events': thin(done['served'], MAX_STEPS)}
            batch['trips'] = thin(done['trips'], MAX_STEPS)
        return batch


def follow(window, sites, country):
    """Read Hubble until it ends or goes silent; the caller starts it again."""
    allow = [arg for f in sites.filters() for arg in ('--allowlist', json.dumps(f, separators=(',', ':')))]
    proc = subprocess.Popen(HUBBLE + allow, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    beat = [time.monotonic()]

    def watchdog():
        while proc.poll() is None:
            if time.monotonic() - beat[0] > STALL:
                proc.kill()
                return
            time.sleep(1)

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        for line in proc.stdout:
            beat[0] = time.monotonic()
            window.ok = True
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if 'lost_events' in message:
                with window.lock:
                    window.lost += int(message['lost_events'].get('num_events_lost') or 0)
            if 'flow' not in message:
                continue
            if time.monotonic() - sites.at > TOPOLOGY_TTL:
                before = sites.owners, sites.nodes
                sites.refresh()
                if before != (sites.owners, sites.nodes):
                    return  # the filters name addresses; start again with new ones
            if window.steps:
                window.steps.add(message['flow'])
            p = packet(message['flow'], sites, country)
            if p:
                window.add(p)
    finally:
        window.ok = False
        proc.kill()
        proc.wait()


class Publisher:
    def __init__(self, url=PUBLISH_URL):
        self.url = urlsplit(url)
        self.conn = None

    def send(self, batch):
        if self.conn is None:
            kind = http.client.HTTPSConnection if self.url.scheme == 'https' else http.client.HTTPConnection
            self.conn = kind(self.url.netloc, timeout=10)
        try:
            with open(TOKEN) as f:  # the kubelet rotates it
                token = f.read().strip()
            self.conn.request('POST', self.url.path, json.dumps(batch, separators=(',', ':')).encode(), {
                'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json', 'User-Agent': 'pillars-live-packets/1'})
            resp = self.conn.getresponse()
            resp.read()
            if resp.status != 200:
                raise OSError(f'publish refused: {resp.status}')
        except (OSError, http.client.HTTPException):
            self.conn.close()
            self.conn = None
            raise


def publish_forever(window, publisher, stop=lambda: False):
    failures = 0
    while not stop():
        time.sleep(INTERVAL if not failures else min(30, 2 ** failures))
        batch = window.take()  # after an outage only the newest packets are worth sending
        if failures:
            horizon = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5)).strftime('%Y-%m-%dT%H:%M:%S')
            batch['events'] = [e for e in batch['events'] if e['t'] >= horizon]
        try:
            publisher.send(batch)
            if failures:
                print('publishing again')
            failures = 0
        except (OSError, http.client.HTTPException) as error:
            failures = min(failures + 1, 5)
            print(f'publish failed: {error}', file=sys.stderr)


def main():
    sites, geo = Sites(), collector.country_reader()

    @functools.lru_cache(maxsize=65536)
    def country(ip):
        return ((geo.get(ip) or {}).get('country') or {}).get('iso_code') if geo else None

    window = Window(Steps(sites, country))
    threading.Thread(target=publish_forever, args=(window, Publisher()), daemon=True).start()
    while True:
        try:
            follow(window, sites, country)
            print('hubble stream ended, reconnecting', file=sys.stderr)
        except OSError as error:
            print(f'hubble stream failed: {error}', file=sys.stderr)
        time.sleep(2)


if __name__ == '__main__':
    main()
