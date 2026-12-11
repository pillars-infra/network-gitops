import importlib.util
import json
from pathlib import Path
import subprocess

PATH = Path(__file__).parents[1] / 'operations/releases/atlantic_mail_observation.py'
spec = importlib.util.spec_from_file_location('mail_observation', PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_projection_does_not_publish_private_workload_fields():
    obj = {'kind': 'StatefulSet', 'metadata': {'generation': 2, 'uid': 'PRIVATE',
           'managedFields': [{'manager': module.WRITER}]},
           'spec': {'replicas': 1, 'template': {'spec': {'nodeName': 'PRIVATE', 'hostNetwork': True,
                    'containers': [{'image': 'image@sha256:abc', 'env': [{'value': 'PRIVATE'}]}]}}},
           'status': {'readyReplicas': 1, 'observedGeneration': 1, 'message': 'PRIVATE'}}
    result = module.project(obj)
    assert result['ready'] and not result['rolloutObserved'] and result['legacyWriterPresent']
    assert 'PRIVATE' not in json.dumps(result)


def test_read_failure_is_unknown_and_raw_errors_are_not_published():
    def runner(argv, **kwargs):
        assert argv[:4] == ['kubectl', '--request-timeout=10s', 'get', 'service']
        assert '-n' in argv and '--show-managed-fields' in argv
        return subprocess.CompletedProcess(argv, 1, '', 'PRIVATE forbidden endpoint')
    assert module.project(module.read('service', 'stalwart', runner)) == {'read': 'unavailable'}


def test_fixed_observation_never_claims_delivery_or_reads_secrets():
    requested = []
    def reader(kind, name):
        requested.append((kind, name))
        return None
    result = module.observe(reader, lambda port: {'connected': True, 'protocol': True})
    assert result['mailDelivery'] == 'unverified'
    assert result['clusterRef'] == 're8ch-atlantic'
    assert not any(kind in ('secret', 'configmap', 'pods/log') for kind, _ in requested)
    assert result['storage'][module.VOLUMES[0]] == {'read': 'unavailable'}


def test_service_and_endpoint_failures_remain_distinct():
    assert module.project({'kind': 'Endpoints', 'subsets': [{'notReadyAddresses': [{'ip': 'PRIVATE'}]}]})['readyBackends'] is False
    result = module.project({'kind': 'Service', 'spec': {'selector': {'app': 'mail'},
                             'externalIPs': ['PRIVATE'], 'ports': [{'port': 443, 'targetPort': 443}]}})
    assert result['httpsTargetIs443'] and result['directAddressConfigured']
    assert 'PRIVATE' not in json.dumps(result)
