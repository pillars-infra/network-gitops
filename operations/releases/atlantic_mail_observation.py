"""Fixed, read-only mail witness for the existing Atlantic SSA identity.

Only categorical commitments leave the runner: no addresses, env, logs,
credentials, object UIDs, node identities or raw Kubernetes errors.
"""
from pathlib import Path
import json
import socket
import ssl
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = yaml.safe_load((ROOT / 'contracts/networking-native-atlantic-mail-system.yaml').read_text())['spec']
TARGET = CONTRACT['target']
WRITER = CONTRACT['authorization']['fieldManager']


def inventory(objects, authorization, namespace):
    workloads, services, bindings = [], [], {}
    for obj in objects:
        kind = obj['kind']
        if kind not in ('StatefulSet', 'Deployment', 'Service'):
            continue
        name = obj['metadata']['name']
        group = obj['apiVersion'].partition('/')[0] if '/' in obj['apiVersion'] else 'core'
        identity = f'{group}/{kind}/{namespace}/{name}'
        if (obj['metadata']['namespace'] != namespace or name not in authorization['objectNames']
                or f'{group}/{kind}' not in authorization['resources']
                or identity not in authorization['forceConflictObjects']):
            raise ValueError('Observation outside reviewed release inventory')
        if kind == 'Service':
            services.append(name)
            continue
        workloads.append((kind.lower(), name))
        pod = obj['spec']['template']['spec']
        for volume in pod.get('volumes', []):
            if 'persistentVolumeClaim' not in volume:
                continue
            paths = {m['mountPath'] for c in pod['containers'] for m in c.get('volumeMounts', [])
                     if m['name'] == volume['name']}
            if len(paths) != 1 or name in bindings:
                raise ValueError('Ambiguous storage binding')
            bindings[name] = (volume['persistentVolumeClaim']['claimName'], paths.pop(), volume['name'])
    if not workloads or not services or not bindings:
        raise ValueError('Incomplete observation inventory')
    return workloads, services, bindings


source = ROOT / CONTRACT['source']['path'] / 'resources.yaml'
WORKLOADS, SERVICES, BINDINGS = inventory(yaml.safe_load_all(source.read_text()),
                                         CONTRACT['authorization'], TARGET['namespace'])
VOLUMES = [binding[0] for binding in BINDINGS.values()]


def read(resource, name, runner=subprocess.run):
    try:
        result = runner(['kubectl', '--request-timeout=10s', 'get', resource, name,
                         '-n', TARGET['namespace'], '--show-managed-fields', '-o', 'json'],
                        capture_output=True, text=True, timeout=15, check=False)
        if result.returncode:
            return None
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def project(obj):
    if obj is None:
        return {'read': 'unavailable'}
    spec, status = obj.get('spec', {}), obj.get('status', {})
    result = {'read': 'ok', 'legacyWriterPresent': any(
        m.get('manager') == WRITER for m in obj.get('metadata', {}).get('managedFields', []))}
    if obj['kind'] in ('StatefulSet', 'Deployment'):
        pod = spec.get('template', {}).get('spec', {})
        result.update(ready=spec.get('replicas', 1) > 0 and status.get('readyReplicas', 0) == spec.get('replicas', 1),
                      rolloutObserved=status.get('observedGeneration', 0) >= obj.get('metadata', {}).get('generation', 1),
                      hostNetwork=pod.get('hostNetwork', False),
                      diagnosticInitPresent=any('diagnostic' in c.get('name', '') or c.get('securityContext', {}).get('privileged', False)
                                                for c in pod.get('initContainers', [])),
                      imagesPinned=all('@sha256:' in c.get('image', '') for c in pod.get('containers', [])))
        binding = BINDINGS.get(obj.get('metadata', {}).get('name'))
        if binding:
            result['dataClaimMatches'] = any(v.get('name') == binding[2] and
                v.get('persistentVolumeClaim', {}).get('claimName') == binding[0] for v in pod.get('volumes', []))
            result['dataMountMatches'] = any(v.get('name') == binding[2] and v.get('mountPath') == binding[1]
                for c in pod.get('containers', []) for v in c.get('volumeMounts', []))
            result['dataRetentionMatches'] = spec.get('persistentVolumeClaimRetentionPolicy') == {
                'whenDeleted': 'Retain', 'whenScaled': 'Retain'}
    elif obj['kind'] == 'Service':
        result.update(selectorPresent=bool(spec.get('selector')),
                      httpsTargetIs443=any(p.get('port') == 443 and p.get('targetPort') == 443 for p in spec.get('ports', [])),
                      directAddressConfigured=bool(spec.get('externalIPs')))
    elif obj['kind'] == 'PersistentVolumeClaim':
        result.update(bound=status.get('phase') == 'Bound', volumeAssigned=bool(spec.get('volumeName')))
    elif obj['kind'] == 'Endpoints':
        result.update(readyBackends=any(s.get('addresses') for s in obj.get('subsets', [])),
                      unreadyBackends=any(s.get('notReadyAddresses') for s in obj.get('subsets', [])))
    return result


def probe(port):
    result = {'connected': False, 'protocol': False}
    try:
        with socket.create_connection(('mail.re8ch.com', port), timeout=5) as raw:
            raw.settimeout(5)
            result['connected'] = True
            if port in (443, 465, 993):
                context = ssl.create_default_context()
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                with context.wrap_socket(raw, server_hostname='mail.re8ch.com') as secured:
                    result['protocol'] = bool(secured.version()) and (port == 443 or
                        secured.recv(512).startswith(b'220' if port == 465 else b'* OK'))
            else:
                result['protocol'] = raw.recv(512).startswith(b'220')
    except (OSError, ValueError):
        pass
    return result


def observe(reader=read, prober=probe):
    return {'clusterRef': TARGET['cluster'], 'scope': 'mail-runtime-observation',
            'workloads': {name: project(reader(kind, name)) for kind, name in WORKLOADS},
            'services': {name: project(reader('service', name)) for name in SERVICES},
            'endpoints': {name: project(reader('endpoints', name)) for name in SERVICES},
            'storage': {name: project(reader('persistentvolumeclaim', name)) for name in VOLUMES},
            'publicProtocols': {str(port): prober(port) for port in (25, 587, 465, 993, 443)},
            'mailDelivery': 'unverified'}


if __name__ == '__main__':
    print(json.dumps(observe(), sort_keys=True))
