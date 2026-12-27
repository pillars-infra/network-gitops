#!/usr/bin/env python3
"""Follow the cluster's own Hubble relay and publish packets as they happen.

Every second: how many packets each site-to-site route delivered, and a few of
them with their exact time. Pods, namespaces, nodes and full addresses stay in
this process. A second in which Hubble could not be read is reported as such,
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
FIELDS = 'time,verdict,IP,l4,node_name,trace_observation_point,is_reply'
HUBBLE = ['hubble', 'observe', '--server', os.environ.get('HUBBLE_SERVER', 'hubble-relay.kube-system.svc:80'),
          '--follow', '--field-mask', FIELDS, '-o', 'json']
PORTS = {**collector.PORTS, 10443: 'https', 4317: 'telemetry', 4318: 'telemetry', 8429: 'telemetry', 8480: 'telemetry', 9964: 'telemetry'}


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

        nets = [(net, self.nodes[node], self.watched(node)) for net, node in self.owners if self.nodes.get(node)]

        def pick(test, pods):
            return [str(net) for net, site, watched in nets if (net.prefixlen < 32) == pods and test(site, watched)]

        out = []
        for site in sorted({s for _, s, _ in nets}):
            def add(point, source, destination):
                if source and destination:
                    out.append(at(point, source_ip=source, destination_ip=destination))

            others = [str(net) for net, s, _ in nets if s != site]
            for point, pods in (('TO_ENDPOINT', True), ('FROM_NETWORK', False)):
                add(point, others, pick(lambda s, w: s == site and w, pods))
            unwatched = [str(net) for net, s, w in nets if s == site and not w]
            for point, pods in (('TO_STACK', True), ('TO_NETWORK', False)):
                add(point, pick(lambda s, w: s != site and w, pods), unwatched)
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
        if src_site == dst_site or here != node or point not in points:
            return None
        return {**base, 'f': src_site, 'to': dst_site}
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


class Window:
    """Counts everything, keeps an even sample of at most MAX_EVENTS packets."""

    def __init__(self):
        self.lock = threading.Lock()
        self.ok = False
        self.lost = 0
        self._reset()

    def _reset(self):
        self.routes = collections.Counter()
        self.events = []
        self.step = 1
        self.seen = 0
        self.since = time.monotonic()

    def add(self, p):
        with self.lock:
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
            self.lost = 0
            self._reset()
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
    window, sites, geo = Window(), Sites(), collector.country_reader()

    @functools.lru_cache(maxsize=65536)
    def country(ip):
        return ((geo.get(ip) or {}).get('country') or {}).get('iso_code') if geo else None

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
