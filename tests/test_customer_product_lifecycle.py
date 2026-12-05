"""Opt-in extracted-package lifecycle on an explicitly selected disposable kind."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = os.environ.get('NETWORK_CUSTOMER_TEST_KUBECONFIG')
CONTEXT = os.environ.get('NETWORK_CUSTOMER_TEST_CONTEXT', '')
pytestmark = pytest.mark.skipif(not CONFIG or not CONTEXT.startswith('kind-'), reason='explicit disposable kind required')


def test_upgrade_restore_and_uninstall_preserve_customer_state(tmp_path):
    namespace = 'customer-product-lifecycle'
    kube = ['kubectl', '--kubeconfig', CONFIG, '--context', CONTEXT]
    helm = ['helm', '--kubeconfig', CONFIG, '--kube-context', CONTEXT]

    def run(args, succeeds=True):
        result = subprocess.run(list(map(str, args)), capture_output=True, text=True, timeout=600)
        assert (result.returncode == 0) == succeeds, result.stderr
        return result.stdout

    def resource(kind, name):
        return json.loads(run(kube + ['get', kind, name, '-n', namespace, '-o', 'json']))

    def state():
        runtime = resource('configmap', 'customer-lifecycle-runtime')
        return {
            'serviceUID': resource('service', 'customer-lifecycle-http')['metadata']['uid'],
            'runtimeUID': runtime['metadata']['uid'], 'runtimeData': runtime['data'],
            'secretUID': run(kube + ['get', 'secret', 'owner-identity', '-n', namespace, '-o', 'jsonpath={.metadata.uid}']),
            'revision': json.loads(run(helm + ['status', 'customer-lifecycle', '-n', namespace, '-o', 'json']))['version'],
        }

    def package(version, response):
        directory = tmp_path / version
        directory.mkdir()
        chart = directory / 'chart'
        shutil.copytree(ROOT / 'tests/fixtures/customer-chart', chart)
        metadata = yaml.safe_load((chart / 'Chart.yaml').read_text())
        metadata['version'] = version
        (chart / 'Chart.yaml').write_text(yaml.safe_dump(metadata))
        # Retention is a chart contract, not a generic installer guarantee.
        (chart / 'templates/runtime.yaml').write_text('''{{- $live := lookup "v1" "ConfigMap" .Release.Namespace "customer-lifecycle-runtime" -}}
apiVersion: v1
kind: ConfigMap
metadata:
  name: customer-lifecycle-runtime
  annotations:
    helm.sh/resource-policy: keep
data:
  setting: {{ if $live }}{{ index $live.data "setting" | quote }}{{ else }}"initial"{{ end }}
''')
        run(['helm', 'package', chart, '--destination', directory])
        archive = next(directory.glob('*.tgz'))
        config = directory / 'customer.yaml'
        config.write_text(yaml.safe_dump({'version': 1, 'installation': 'customer-lifecycle', 'namespace': namespace,
            'chart': {'path': archive.name, 'sha256': hashlib.sha256(archive.read_bytes()).hexdigest()},
            'values': {'response': response, 'bootstrap': False}}))
        bundle = directory / 'package.tgz'
        run([sys.executable, ROOT / 'operations/customer/network_product.py', 'pack', '--config', config, '--output', bundle])
        extracted = directory / 'package'
        extracted.mkdir()
        with tarfile.open(bundle) as stream:
            stream.extractall(extracted, filter='data')
        return extracted

    def install(package, evidence, succeeds=True):
        run([sys.executable, package / 'operations/customer/network_product.py', 'install', '--driver', 'helm',
             '--config', package / 'customer.yaml', '--kubeconfig', CONFIG, '--context', CONTEXT,
             '--directory', tmp_path / evidence, '--bootstrap', '--apply'], succeeds)

    def probe(expected):
        assert run(kube + ['get', '--raw=/api/v1/namespaces/' + namespace + '/services/customer-lifecycle-http:8080/proxy/health']) == expected

    run(kube + ['create', 'namespace', namespace])
    try:
        run(kube + ['create', 'secret', 'generic', 'owner-identity', '-n', namespace, '--from-literal=identity=synthetic-fixture'])
        first, second = package('0.1.0', 'first'), package('0.2.0', 'second')
        install(first, 'install'); probe('first')
        assert state()['revision'] == 1
        run(kube + ['patch', 'configmap', 'customer-lifecycle-runtime', '-n', namespace, '--type=merge', '-p', '{"data":{"setting":"daily-change"}}'])
        original = state()
        install(second, 'upgrade'); probe('second')
        assert state() == {**original, 'revision': 2}
        install(first, 'install', succeeds=False); probe('second')
        install(first, 'restore'); probe('first')
        assert state() == {**original, 'revision': 3}
        install(first, 'restore')
        assert state() == {**original, 'revision': 3}
        run(kube + ['rollout', 'restart', 'deployment/customer-lifecycle-http', '-n', namespace])
        run(kube + ['rollout', 'status', 'deployment/customer-lifecycle-http', '-n', namespace, '--timeout=180s'])
        probe('first')
        assert state() == {**original, 'revision': 3}
        run(helm + ['uninstall', 'customer-lifecycle', '-n', namespace])
        for kind in ('deployment', 'service', 'configmap'):
            assert not run(kube + ['get', kind, 'customer-lifecycle-http', '-n', namespace, '--ignore-not-found', '-o', 'name']).strip()
        assert run(kube + ['get', 'secret', 'owner-identity', '-n', namespace, '-o', 'jsonpath={.metadata.uid}']) == original['secretUID']
        retained = resource('configmap', 'customer-lifecycle-runtime')
        assert retained['metadata']['uid'] == original['runtimeUID'] and retained['data'] == original['runtimeData']
        assert run(kube + ['get', 'namespace', namespace, '-o', 'name']).strip()
    finally:
        # Only this test's disposable namespace; do not block on finalizers.
        run(kube + ['delete', 'namespace', namespace, '--ignore-not-found', '--wait=false'])
