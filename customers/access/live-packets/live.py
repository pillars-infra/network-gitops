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

PUBLISH_URL = os.environ.get('PUBLISH_URL', 'https://pilrs.org/api/public/live/publish')
TOKEN = os.environ.get('TOKEN_FILE', '/identity/token')
INTERVAL = float(os.environ.get('INTERVAL', '1'))
MAX_EVENTS = 60          # per second, evenly spaced, for the moving dots
STALL = 30               # seconds without a line before Hubble is restarted
TOPOLOGY_TTL = 300
# One packet passes several trace points. Count it where it is handed over:
# to the receiving endpoint or host, or to the wire when it leaves for the internet.
DELIVERED = {'TO_ENDPOINT', 'TO_STACK'}
SENT = {'TO_NETWORK'}
HUBBLE = ['hubble', 'observe', '--server', os.environ.get('HUBBLE_SERVER', 'hubble-relay.kube-system.svc:80'), '--follow',
          '--type', 'trace:to-endpoint', '--type', 'trace:to-stack', '--type', 'trace:to-network', '-o', 'json']


class Sites:
    def __init__(self):
        self.refresh()

    def refresh(self):
        self.nodes, self.owners = collector.topology()
        self.at = time.monotonic()
        self.lookup = functools.lru_cache(maxsize=65536)(self._lookup)

    def _lookup(self, ip):
        try:
            addr = ipaddress.ip_address(ip)
        except (TypeError, ValueError):
            return None, None
        for net, node in self.owners:
            if addr in net:
                return self.nodes.get(node), addr
        return None, addr

    def reporter(self, name):
        return self.nodes.get((name or '').rsplit('/', 1)[-1])  # "cluster/node"


def packet(flow, sites, country=lambda ip: None):
    """The public view of one trace event, or None when it is not a cross-site packet."""
    point = flow.get('trace_observation_point')
    if not flow.get('time') or flow.get('verdict') not in ('FORWARDED', None):
        return None
    ip = flow.get('IP') or {}
    src_site, src = sites.lookup(ip.get('source'))
    dst_site, dst = sites.lookup(ip.get('destination'))
    here = sites.reporter(flow.get('node_name'))
    base = {'t': flow['time'][:23] + 'Z', 'k': collector.kind(flow)}
    if src_site and dst_site:
        if src_site == dst_site or here != dst_site or point not in DELIVERED:
            return None
        return {**base, 'f': src_site, 'to': dst_site}
    local, world = (dst_site, src) if dst_site else (src_site, dst)
    if not local or world is None or here != local or not world.is_global or world.version != 4:
        return None
    incoming = world is src
    if point not in (DELIVERED if incoming else SENT):
        return None
    # A reply travels against the direction in which the connection was opened.
    opened_outside = incoming != bool(flow.get('is_reply'))
    out = {**base, 'to': local, 'd': 'in' if opened_outside else 'out',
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
    proc = subprocess.Popen(HUBBLE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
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
                sites.refresh()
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
