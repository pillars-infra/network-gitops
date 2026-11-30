#!/usr/bin/env python3
"""Verify the local bootstrap binding and exact authority before mail recovery."""
import json
import subprocess
from pathlib import Path

import yaml


def main():
    root = Path(__file__).resolve().parents[2]
    objects = [o for o in yaml.safe_load_all((root / 'operations/releases/atlantic-platform-bootstrap-rbac.yaml').read_text()) if o]
    role = next(o for o in objects if o.get('kind') == 'Role' and o['metadata']['name'] == 'github-cloud-ssa-atlantic-mail-system')
    binding = next(o for o in objects if o.get('kind') == 'RoleBinding' and o['metadata']['name'] == role['metadata']['name'])
    namespace = role['metadata']['namespace']
    def kubectl(*args, body=None):
        return subprocess.run(['kubectl', '--request-timeout=10s', *args], input=body, text=True, capture_output=True, check=True).stdout
    context = json.loads(kubectl('config', 'view', '--minify', '-o', 'json'))
    if context['contexts'][0]['context']['cluster'] != 're8ch-atlantic':
        raise SystemExit('refuse non-Atlantic kubeconfig context')
    actual_role = json.loads(kubectl('get', 'role', role['metadata']['name'], '-n', namespace, '-o', 'json'))
    actual_binding = json.loads(kubectl('get', 'rolebinding', binding['metadata']['name'], '-n', namespace, '-o', 'json'))
    if actual_role['rules'] != role['rules'] or actual_binding['roleRef'] != binding['roleRef'] or actual_binding['subjects'] != binding['subjects']:
        raise SystemExit('Atlantic local bootstrap authority differs from reviewed declaration')
    for rule in role['rules']:
        for group in rule['apiGroups']:
            for resource in rule['resources']:
                for name in rule['resourceNames']:
                    for verb in rule['verbs']:
                        review = {'apiVersion': 'authorization.k8s.io/v1', 'kind': 'SubjectAccessReview', 'spec': {'user': binding['subjects'][0]['name'], 'resourceAttributes': {'namespace': namespace, 'group': group, 'resource': resource, 'name': name, 'verb': verb}}}
                        result = json.loads(kubectl('create', '-f', '-', '-o', 'json', body=json.dumps(review)))
                        if not result.get('status', {}).get('allowed'):
                            raise SystemExit(f'Atlantic authorization denied: {verb} {resource}/{name}')
    print('Atlantic local mail bootstrap binding and exact authorization verified')


if __name__ == '__main__':
    main()
