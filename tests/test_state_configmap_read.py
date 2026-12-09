import subprocess
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'operations/releases'))
from read_state_configmap import read


def test_state_body_retries_transient_dns_without_changing_exact_scope(tmp_path):
    calls, delays = [], []
    def runner(argv, **kwargs):
        calls.append(argv)
        if len(calls) < 3:
            return subprocess.CompletedProcess(argv, 1, '', 'lookup private: server misbehaving')
        return subprocess.CompletedProcess(argv, 0, '{"kind":"ConfigMap"}', '')
    output = tmp_path / 'state.json'
    read('ops', 'networking-native-ops', output, runner, delays.append)
    assert output.read_text() == '{"kind":"ConfigMap"}'
    assert calls == [['kubectl', 'get', 'configmap', 'ssa-state-networking-native-ops',
                      '--namespace', 'ops', '--ignore-not-found', '-o', 'json']] * 3
    assert delays == [1, 2]


def test_state_body_never_accepts_or_leaks_persistent_dns_failure(tmp_path):
    calls = []
    def runner(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, '', 'lookup private: server misbehaving')
    output = tmp_path / 'state.json'
    with pytest.raises(RuntimeError, match='API transport or availability failure') as error:
        read('ops', 'networking-native-ops', output, runner, lambda _: None)
    assert len(calls) == 3
    assert not output.exists()
    assert 'private' not in str(error.value)


def test_state_body_does_not_retry_forbidden(tmp_path):
    calls = []
    def runner(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, '', 'Forbidden: private')
    with pytest.raises(RuntimeError, match='authorization denied'):
        read('ops', 'networking-native-ops', tmp_path / 'state.json', runner, lambda _: None)
    assert len(calls) == 1
