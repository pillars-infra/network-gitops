#!/usr/bin/env python3
"""Opt-in real API regression for a customer recipe predating a completed rollout.

Does not trigger a rollout or alter a recipe. It requires the already-observed
revision mismatch, then runs ordinary non-force native reconciliation twice.
Python and kubectl are test dependencies only, not product runtime dependencies.
All detailed evidence stays in a new operator-private directory.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--binary', required=True)
    p.add_argument('--config', required=True)
    p.add_argument('--kubeconfig', required=True)
    p.add_argument('--state-dir', required=True)
    p.add_argument('--output-dir', required=True)
    p.add_argument('--target-uid', required=True)
    p.add_argument('--deployment-path', required=True)
    p.add_argument('--kubectl', nargs='+', default=['kubectl'])
    a = p.parse_args()
    out = Path(a.output_dir)
    out.mkdir(mode=0o700, exist_ok=False)

    def write(name, value):
        fd = os.open(out / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump(value, f, indent=2)
            f.write('\n')

    def get(path):
        r = subprocess.run(a.kubectl + ['--kubeconfig', a.kubeconfig, 'get', '--raw', path],
                           capture_output=True, text=True, check=True)
        return json.loads(r.stdout)

    def digest(v):
        return hashlib.sha256(json.dumps(v, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

    config = json.loads(Path(a.config).read_text())
    assert config['profile'] == 'customer'
    assert config['customer']['targetUID'] == a.target_uid
    assert get('/api/v1/namespaces/kube-system')['metadata']['uid'] == a.target_uid
    recipe_file = Path(config['customer']['recipeFile'])
    recipe_bytes = recipe_file.read_bytes()
    recipe = json.loads(recipe_bytes)
    selected = [x for x in recipe['resources'] if x['path'] == a.deployment_path]
    assert len(selected) == 1 and not selected[0]['retain']
    doc = selected[0]['document']
    assert doc['apiVersion'] == 'apps/v1' and doc['kind'] == 'Deployment'
    key = 'deployment.kubernetes.io/revision'
    committed = doc['metadata']['annotations'][key]
    before = get(a.deployment_path)
    uid = before['metadata']['uid']
    assert uid == selected[0]['expectedUID']
    revision = before['metadata']['annotations'][key]
    assert revision != committed, 'requires an existing recipe followed by a completed rollout'
    assert before['status']['observedGeneration'] == before['metadata']['generation']
    spec_sha = digest(before['spec'])
    write('before.json', before)
    runs = []
    for i in range(2):
        common = ['--config', a.config, '--kubeconfig', a.kubeconfig, '--state-dir', a.state_dir]
        planned = subprocess.run([a.binary, 'plan'] + common, capture_output=True, text=True)
        write(f'plan-{i}.json', {'exitCode': planned.returncode, 'stdout': planned.stdout, 'stderr': planned.stderr})
        planned.check_returncode()
        plan = json.loads(planned.stdout)['plan']
        assert plan['profile'] == 'customer' and not plan['precheck']['legacyAuthorityRead']
        applied = subprocess.run([a.binary, 'install'] + common + ['--approve', '--expect-digest', plan['digest'],
                                  '--receipt', str(out / f'receipt-{i}.json')], capture_output=True, text=True)
        write(f'install-{i}.json', {'exitCode': applied.returncode, 'stdout': applied.stdout, 'stderr': applied.stderr})
        applied.check_returncode()
        after = get(a.deployment_path)
        assert after['metadata']['uid'] == uid
        assert after['metadata']['annotations'][key] == revision
        assert digest(after['spec']) == spec_sha
        assert recipe_file.read_bytes() == recipe_bytes
        assert not any('f:' + key in e.get('fieldsV1', {}).get('f:metadata', {}).get('f:annotations', {})
                       for e in after['metadata'].get('managedFields', [])
                       if e['manager'] == 'pillars-installer' and not e.get('subresource'))
        write(f'after-{i}.json', after)
        runs.append({'exitCode': 0, 'digest': plan['digest'], 'legacyAuthorityRead': False})
    summary = {'scope': 'real customer API regression after an existing Deployment rollout',
               'runs': runs, 'recipeBytesUnchanged': True, 'deploymentUIDUnchanged': True,
               'deploymentSpecUnchanged': True, 'liveControllerRevisionPreserved': True,
               'forceOwnershipUsed': False, 'rolloutTriggeredByThisTest': False}
    write('summary.json', summary)
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
