#!/usr/bin/env python3
"""In-cluster projector for the public AdvFab field snapshot (advfab.org/snapshot/).

Runs inside the customer's cluster (CronJob). Lists the Advanced Fabric
evidence resources, keeps only counts, states, booleans, timestamps and
domain-separated SHA-256 fingerprints, and writes the result into the
ConfigMap kube-system/advfab-public-snapshot. Raw objects never leave the pod.
"""
import collections, datetime as dt, hashlib, json, os, ssl, urllib.parse, urllib.request

NS, CM = 'kube-system', 'advfab-public-snapshot'
GROUP = '/apis/networking.advfab.org/v1alpha1'
DOMAIN = 'advfab.org/public-v1'
SA = '/var/run/secrets/kubernetes.io/serviceaccount'


def fingerprint(identifier):
    return hashlib.sha256(f'{DOMAIN}\0{identifier}'.encode()).hexdigest()[:12]


def seconds(value):
    # Second precision: fractional seconds would trip the site's private-address filter (e.g. ":10.5").
    if not value:
        return None
    parsed = dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return parsed.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def project(assessments, triangles, episodes, cluster, now):
    rows = []
    for item in assessments:
        status = item.get('status') or {}
        ready = status.get('nodeReady')
        rows.append({'id': fingerprint(item['metadata']['name']), 'state': str(status.get('state') or 'Unknown'),
                     'nodeReady': ready if isinstance(ready, bool) else None,
                     'pathEvidence': len(status.get('pathEvidence') or {}),
                     'evidenceRefs': len(status.get('evidenceRefs') or []),
                     'observedAt': seconds(status.get('observedAt'))})
    rows.sort(key=lambda r: r['id'])
    tris = sorted(({'id': fingerprint(t['metadata']['name']), 'state': str((t.get('status') or {}).get('state') or 'Unknown'),
                    'vertices': len((t.get('status') or {}).get('vertices') or []),
                    'edges': len((t.get('status') or {}).get('edges') or []),
                    'missingEvidence': len((t.get('status') or {}).get('missingEvidence') or [])} for t in triangles),
                  key=lambda t: t['id'])
    episode_states = collections.Counter(str((e.get('status') or {}).get('state') or 'unknown') for e in episodes)
    nodes = [r['nodeReady'] for r in rows if r['nodeReady'] is not None]
    return {
        'schemaVersion': '1.0.0',
        'generatedAt': now.astimezone(dt.timezone.utc).replace(microsecond=0).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'privacy': {'method': 'SHA-256', 'domain': DOMAIN, 'digestLength': 12, 'rawIdentifiersPublished': False},
        'source': {'cluster': fingerprint(cluster), 'api': 'networking.advfab.org', 'headlampView': 'Advanced Fabric'},
        'totals': {'pathAssessments': len(rows), 'tradeoffTriangles': len(tris),
                   'observationEpisodes': {'returned': len(episodes), 'capped': False}},
        'stateDistribution': {'pathAssessments': dict(collections.Counter(r['state'] for r in rows).most_common()),
                              'tradeoffTriangles': dict(collections.Counter(t['state'] for t in tris).most_common()),
                              'observationEpisodes': dict(episode_states.most_common())},
        'nodeReadiness': {'true': sum(nodes), 'false': len(nodes) - sum(nodes)},
        'pathAssessments': rows,
        'triangles': tris,
    }


def kube(method, path, body=None):
    ctx = ssl.create_default_context(cafile=f'{SA}/ca.crt')
    api = f"https://{os.environ['KUBERNETES_SERVICE_HOST']}:{os.environ['KUBERNETES_SERVICE_PORT']}"
    request = urllib.request.Request(api + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={'Authorization': 'Bearer ' + open(f'{SA}/token').read().strip(),
                                              'Content-Type': 'application/merge-patch+json'})
    with urllib.request.urlopen(request, context=ctx, timeout=60) as response:
        return json.load(response)


def list_all(resource):
    items, token = [], ''
    while True:
        query = urllib.parse.urlencode({'limit': 500, **({'continue': token} if token else {})})
        page = kube('GET', f'{GROUP}/{resource}?{query}')
        items += page.get('items', [])
        token = page.get('metadata', {}).get('continue')
        if not token:
            return items


def main():
    doc = project(list_all('networkpathassessments'), list_all('tradeofftriangles'),
                  list_all('networkobservationepisodes'), os.environ['CLUSTER_ID'], dt.datetime.now(dt.timezone.utc))
    kube('PATCH', f'/api/v1/namespaces/{NS}/configmaps/{CM}', {'data': {'snapshot.json': json.dumps(doc, separators=(',', ':'))}})
    print(json.dumps(doc['totals']))


if __name__ == '__main__':
    main()
