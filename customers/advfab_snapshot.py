#!/usr/bin/env python3
"""Read the in-cluster AdvFab snapshot and re-validate it against the public allowlist.

The projector (customers/access/advfab-snapshot) already keeps only counts,
states, timestamps and fingerprints; this rebuilds the document field by field
so nothing outside the allowlist can reach advfab.org.
"""
import json, re, subprocess, sys

ID = re.compile(r'^[0-9a-f]{12}$')
STATE = re.compile(r'^[A-Za-z][A-Za-z-]{0,31}$')
TIME = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$')
MAX_ROWS = 500


def _count(value):
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 10_000_000:
        raise ValueError('invalid count')
    return value


def _state(value):
    if not isinstance(value, str) or not STATE.match(value):
        raise ValueError('invalid state')
    return value


def _distribution(value):
    return {_state(k): _count(v) for k, v in dict(value).items()}


def validate(raw):
    if raw.get('privacy') != {'method': 'SHA-256', 'domain': 'advfab.org/public-v1', 'digestLength': 12, 'rawIdentifiersPublished': False}:
        raise ValueError('invalid privacy contract')
    if not TIME.match(str(raw.get('generatedAt', ''))):
        raise ValueError('invalid generatedAt')
    rows = []
    for item in raw['pathAssessments'][:MAX_ROWS]:
        if not ID.match(str(item.get('id'))):
            raise ValueError('invalid public fingerprint')
        observed = item.get('observedAt')
        if observed is not None and not TIME.match(str(observed)):
            raise ValueError('invalid observedAt')
        ready = item.get('nodeReady')
        rows.append({'id': item['id'], 'state': _state(item['state']), 'nodeReady': ready if isinstance(ready, bool) else None,
                     'pathEvidence': _count(item['pathEvidence']), 'evidenceRefs': _count(item['evidenceRefs']), 'observedAt': observed})
    triangles = []
    for t in raw['triangles'][:MAX_ROWS]:
        if not ID.match(str(t.get('id'))):
            raise ValueError('invalid public fingerprint')
        triangles.append({'id': t['id'], 'state': _state(t['state']), 'vertices': _count(t['vertices']),
                          'edges': _count(t['edges']), 'missingEvidence': _count(t['missingEvidence'])})
    if not ID.match(str(raw['source']['cluster'])):
        raise ValueError('invalid cluster fingerprint')
    totals = raw['totals']
    doc = {
        'schemaVersion': '1.0.0', 'generatedAt': raw['generatedAt'], 'privacy': raw['privacy'],
        'source': {'cluster': raw['source']['cluster'], 'api': 'networking.advfab.org', 'headlampView': 'Advanced Fabric'},
        'totals': {'pathAssessments': _count(totals['pathAssessments']), 'tradeoffTriangles': _count(totals['tradeoffTriangles']),
                   'observationEpisodes': {'returned': _count(totals['observationEpisodes']['returned']),
                                           'capped': bool(totals['observationEpisodes']['capped'])}},
        'stateDistribution': {k: _distribution(raw['stateDistribution'][k]) for k in ('pathAssessments', 'tradeoffTriangles', 'observationEpisodes')},
        'nodeReadiness': {'true': _count(raw['nodeReadiness']['true']), 'false': _count(raw['nodeReadiness']['false'])},
        'pathAssessments': rows,
        'triangles': triangles,
    }
    if len(rows) != doc['totals']['pathAssessments'] or sum(doc['stateDistribution']['pathAssessments'].values()) != len(rows):
        raise ValueError('assessment count mismatch')
    return doc


def collect():
    data = subprocess.run(['kubectl', 'get', 'configmap/advfab-public-snapshot', '-n', 'kube-system', '-o', 'json'],
                          check=True, capture_output=True, text=True).stdout
    return validate(json.loads(json.loads(data)['data']['snapshot.json']))


if __name__ == '__main__':
    if sys.argv[1:] != ['collect']:
        sys.exit('usage: advfab_snapshot.py collect')
    print(json.dumps(collect(), separators=(',', ':')))
