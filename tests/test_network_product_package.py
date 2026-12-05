"""Distribution boundary: deterministic private bytes, offline source and tamper refusal."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'operations/customer/network_product.py'
spec = importlib.util.spec_from_file_location('network_product', CLI)
product = importlib.util.module_from_spec(spec)
spec.loader.exec_module(product)


def fixture(tmp_path):
    subprocess.run(['helm', 'package', str(ROOT / 'tests/fixtures/customer-chart'), '--destination', str(tmp_path)], check=True, capture_output=True)
    chart = next(tmp_path.glob('*.tgz'))
    config = tmp_path / 'customer.yaml'
    config.write_text(yaml.safe_dump({'version': 1, 'installation': 'customer-package', 'namespace': 'default',
        'chart': {'path': chart.name, 'sha256': hashlib.sha256(chart.read_bytes()).hexdigest()},
        'values': {'response': 'package-first', 'bootstrap': True}}))
    return config


def test_deterministic_private_offline_package_and_tamper_refusal(tmp_path):
    config = fixture(tmp_path)
    a, b = tmp_path / 'a.tgz', tmp_path / 'b.tgz'
    product.pack(config, a)
    product.pack(config, b)
    assert a.read_bytes() == b.read_bytes()
    assert a.stat().st_mode & 0o777 == 0o600
    target = tmp_path / 'extracted'
    target.mkdir()
    with tarfile.open(a) as tar:
        tar.extractall(target, filter='data')
    launcher = [sys.executable, str(target / 'operations/customer/network_product.py')]
    doctor = subprocess.run(launcher + ['doctor'], capture_output=True, text=True, check=True)
    assert json.loads(doctor.stdout)['package'] == 'verified'
    assert not json.loads(doctor.stdout)['clusterContacted']
    subprocess.run(launcher + ['prepare', '--help'], check=True, capture_output=True)
    (target / 'operations/releases/customer_install.py').write_text('raise RuntimeError("must not run")')
    rejected = subprocess.run(launcher + ['prepare', '--help'], capture_output=True, text=True)
    assert rejected.returncode != 0 and 'integrity' in rejected.stderr
    assert 'RuntimeError' not in rejected.stderr


def test_chart_integrity_and_evidence_boundaries(tmp_path):
    config = fixture(tmp_path)
    chart = next(tmp_path.glob('*.tgz'))
    chart.write_bytes(b'not the reviewed archive')
    with pytest.raises(ValueError, match='digest mismatch'):
        product.pack(config, tmp_path / 'bad.tgz')
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    (evidence / 'receipt.json').write_text('{"delivery":"applied"}')
    output = tmp_path / 'index.json'
    product.evidence(evidence, output)
    index = json.loads(output.read_text())
    assert index['functionalVerification'] == 'unverified'
    assert 'delivery' not in output.read_text()
    with pytest.raises(ValueError, match='outside'):
        product.evidence(evidence, evidence / 'index.json')
    (evidence / 'unsafe').symlink_to(output)
    with pytest.raises(ValueError, match='symlink'):
        product.evidence(evidence, output)


CONFIG = os.environ.get('NETWORK_CUSTOMER_TEST_KUBECONFIG')
CONTEXT = os.environ.get('NETWORK_CUSTOMER_TEST_CONTEXT', '')
@pytest.mark.skipif(not CONFIG or not CONTEXT.startswith('kind-'), reason='explicit disposable kind only')
def test_extracted_package_install_replay_and_http(tmp_path):
    config = fixture(tmp_path)
    archive = tmp_path / 'customer.tgz'
    product.pack(config, archive)
    target = tmp_path / 'package'
    target.mkdir()
    with tarfile.open(archive) as tar:
        tar.extractall(target, filter='data')
    cli = [sys.executable, str(target / 'operations/customer/network_product.py')]
    connection = ['--kubeconfig', CONFIG, '--context', CONTEXT]
    plan, receipt = tmp_path / 'plan.json', tmp_path / 'receipt.json'
    def run(args):
        return subprocess.run(args, check=True, capture_output=True, text=True, timeout=600).stdout
    try:
        accepted = json.loads(run(cli + ['prepare', *connection, '--config', str(target / 'customer.yaml'), '--plan', str(plan)]))['planDigest']
        apply = cli + ['apply', *connection, '--plan', str(plan), '--digest', accepted, '--receipt', str(receipt), '--bootstrap']
        run(apply)
        kube = ['kubectl', '--kubeconfig', CONFIG, '--context', CONTEXT]
        uid = run(kube + ['get', 'service', 'customer-package-http', '-o', 'jsonpath={.metadata.uid}'])
        assert run(kube + ['get', '--raw=/api/v1/namespaces/default/services/customer-package-http:8080/proxy/health']) == 'package-first'
        run(apply)
        assert run(kube + ['get', 'service', 'customer-package-http', '-o', 'jsonpath={.metadata.uid}']) == uid
        assert json.loads(receipt.read_text())['functionalVerification'] == 'unverified'
    finally:
        subprocess.run(['kubectl', '--kubeconfig', CONFIG, '--context', CONTEXT, 'delete', 'deployment,service,configmap,role,rolebinding', '-l', 'networking.re8ch.com/customer-installation=customer-package', '--ignore-not-found'], capture_output=True)


def test_daily_cli_forwarding_requires_explicit_target_and_preserves_arguments(tmp_path):
    fake = tmp_path / 'kubectl'
    fake.write_text('#!' + sys.executable + '\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n')
    fake.chmod(0o700)
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ['PATH'])
    cli = [sys.executable, str(CLI)]
    args = ['--kubeconfig', '/private/customer.yaml', '--context', 'owner', '--namespace', 'edge-test', '--deployment', 'customer-cli']
    p = subprocess.run(cli + ['edge', *args, '--', 'status', '--format', 'json'], env=env, check=True, capture_output=True, text=True)
    assert json.loads(p.stdout) == ['--kubeconfig=/private/customer.yaml', '--context=owner', '--namespace=edge-test', 'exec', 'deployment/customer-cli', '--', 'python3', '-m', 'public_edge_manager.edgectl', 'status', '--format', 'json']
    absent = subprocess.run(cli + ['edge', '--', 'status'], env=env, capture_output=True)
    assert absent.returncode != 0
    among = tmp_path / 'amongctl'
    among.write_text(fake.read_text())
    among.chmod(0o700)
    p = subprocess.run(cli + ['among', '--context', 'owner', 'status'], env=env, check=True, capture_output=True, text=True)
    assert json.loads(p.stdout) == ['--context', 'owner', 'status']


def test_reviewed_daily_scripts_are_vendored_and_preferred_over_path(tmp_path):
    config = fixture(tmp_path)
    source = tmp_path / 'reviewed.py'
    source.write_text('import json,sys\nprint(json.dumps({"version":"test-only", "args":sys.argv[1:]}))\n')
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    package = tmp_path / 'with-cli.tgz'
    declarations = [name + '=' + sha + '=' + str(source) for name in ('amongctl', 'advfab')]
    product.pack(config, package, declarations)
    target = tmp_path / 'with-cli'
    target.mkdir()
    with tarfile.open(package) as tar:
        tar.extractall(target, filter='data')
    cli = [sys.executable, str(target / 'operations/customer/network_product.py')]
    for name in ('among', 'advfab'):
        p = subprocess.run(cli + [name, '--version'], capture_output=True, text=True, check=True)
        assert json.loads(p.stdout) == {'version': 'test-only', 'args': ['--version']}
        p = subprocess.run(cli + [name, '--context', 'test', 'status'], capture_output=True, text=True, check=True)
        assert json.loads(p.stdout)['args'] == ['--context', 'test', 'status']
    bad = ['amongctl=' + '0' * 64 + '=' + str(source)]
    with pytest.raises(ValueError, match='digest mismatch'):
        product.pack(config, tmp_path / 'bad-cli.tgz', bad)
    (target / 'bin/amongctl.py').write_text('print("modified")')
    p = subprocess.run(cli + ['among', '--version'], capture_output=True, text=True)
    assert p.returncode != 0 and 'integrity' in p.stderr


@pytest.mark.skipif(not CONFIG or not CONTEXT.startswith('kind-'), reason='explicit disposable kind only')
@pytest.mark.parametrize('driver', ['ssa', 'helm'])
def test_single_command_install_preview_replay_and_input_fences(tmp_path, driver):
    config = fixture(tmp_path)
    content = yaml.safe_load(config.read_text())
    content['installation'] = 'single-command-' + driver
    content['values']['bootstrap'] = False
    config.write_text(yaml.safe_dump(content))
    archive = tmp_path / 'one-command.tgz'
    product.pack(config, archive)
    extracted = tmp_path / 'one-command'
    extracted.mkdir()
    with tarfile.open(archive) as tar:
        tar.extractall(extracted, filter='data')
    cli = [sys.executable, str(extracted/'operations/customer/network_product.py')]
    directory = tmp_path/'run'
    args = ['install', '--driver', driver, '--config', str(extracted/'customer.yaml'), '--kubeconfig', CONFIG, '--context', CONTEXT, '--directory', str(directory), '--bootstrap']
    kube = ['kubectl', '--kubeconfig', CONFIG, '--context', CONTEXT]
    name = content['installation'] + '-http'
    def run(command, success=True):
        result = subprocess.run(command, capture_output=True, text=True, timeout=600)
        assert (result.returncode == 0) == success, result.stderr
        return result.stdout
    try:
        preview_args = list(args)
        preview_args[preview_args.index('--directory') + 1] = str(tmp_path/'preview')
        preview = json.loads(run(cli + preview_args + ['--preview']))
        assert preview['mode'] == 'preview' and not preview['clusterMutation']
        missing = run(kube + ['get', 'service', name, '--ignore-not-found', '-o', 'name'])
        assert not missing.strip()
        first = json.loads(run(cli + args + ['--apply']))
        assert first['mode'] == 'install' and not first['reusedPlan']
        uid = run(kube + ['get', 'service', name, '-o', 'jsonpath={.metadata.uid}'])
        assert run(kube + ['get', '--raw=/api/v1/namespaces/default/services/' + name + ':8080/proxy/health']) == 'package-first'
        replay = json.loads(run(cli + args + ['--apply']))
        assert replay['reusedPlan']
        assert uid == run(kube + ['get', 'service', name, '-o', 'jsonpath={.metadata.uid}'])
        if driver == 'helm':
            assert replay['receipt']['delivery'] == 'accepted-replay'
            assert replay['receipt']['releaseRevision'] == first['receipt']['releaseRevision'] == 1
        # Corruption must stop before handing a changed plan to the adapter.
        saved = (directory/'plan.json').read_bytes()
        (directory/'plan.json').write_bytes(saved + b' ')
        run(cli + args + ['--apply'], success=False)
        (directory/'plan.json').write_bytes(saved)
        changed = list(args)
        changed[changed.index('--context') + 1] = 'another-context'
        run(cli + changed + ['--apply'], success=False)
        assert directory.stat().st_mode & 0o777 == 0o700
    finally:
        if driver == 'helm':
            subprocess.run(['helm', 'uninstall', content['installation'], '--kubeconfig', CONFIG, '--kube-context', CONTEXT, '-n', 'default'], capture_output=True)
        else:
            subprocess.run(kube + ['delete', 'deployment,service,configmap', '-l', 'networking.re8ch.com/customer-installation=' + content['installation'], '--ignore-not-found'], capture_output=True)


def test_fabricctl_alias_and_manifest_shadow_refusal(tmp_path):
    config = fixture(tmp_path)
    script = tmp_path / 'fabricctl.py'
    script.write_text('print("fabricctl-reference")\n')
    archive = tmp_path / 'cli.tgz'
    product.pack(config, archive, ['fabricctl=' + product.digest(script.read_bytes()) + '=' + str(script)])
    target = tmp_path / 'package'
    with tarfile.open(archive) as tar:
        tar.extractall(target, filter='data')
    launcher = [sys.executable, str(target / 'operations/customer/network_product.py')]
    for selector in ('fabricctl', 'advfab'):
        result = subprocess.run(launcher + [selector, '--version'], capture_output=True, text=True)
        assert result.returncode == 0 and result.stdout.strip() == 'fabricctl-reference'
    (target / 'bin/fabricctl').write_text('#!/bin/sh\necho must-not-run\n')
    (target / 'bin/fabricctl').chmod(0o700)
    result = subprocess.run(launcher + ['fabricctl', '--version'], capture_output=True, text=True)
    assert result.returncode != 0 and 'must-not-run' not in result.stdout


def test_vendoring_rejects_wrapper_and_duplicate_family(tmp_path):
    config = fixture(tmp_path)
    wrapper = tmp_path / 'advfab.py'
    wrapper.write_text('__network_product_delegate__ = "fabricctl"\n')
    declaration = 'advfab=' + product.digest(wrapper.read_bytes()) + '=' + str(wrapper)
    with pytest.raises(ValueError, match='vendor cli/fabricctl.py'):
        product.pack(config, tmp_path / 'bad.tgz', [declaration])
    wrapper.write_text('print("legacy monolithic advfab")\n')
    d = product.digest(wrapper.read_bytes()) + '=' + str(wrapper)
    with pytest.raises(ValueError, match='duplicate'):
        product.pack(config, tmp_path / 'bad.tgz', ['advfab=' + d, 'fabricctl=' + d])
    product.pack(config, tmp_path / 'legacy.tgz', ['advfab=' + d])
    with tarfile.open(tmp_path / 'legacy.tgz') as tar:
        tar.extractall(tmp_path / 'legacy', filter='data')
    command = [sys.executable, str(tmp_path / 'legacy/operations/customer/network_product.py'), 'fabricctl', '--version']
    assert subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip() == 'legacy monolithic advfab'


def test_native_cli_manifest_and_platform_boundary(tmp_path, monkeypatch):
    config = fixture(tmp_path)
    binary = tmp_path / 'fabricctl'
    header = bytearray(64)
    header[:6] = b'\x7fELF\x02\x01'
    header[18:20] = (62).to_bytes(2, 'little')
    binary.write_bytes(header)
    archive = tmp_path / 'native.tgz'
    product.pack(config, archive, ['fabricctl=' + product.digest(header) + '=' + str(binary)])
    target = tmp_path / 'native'
    with tarfile.open(archive) as tar:
        tar.extractall(target, filter='data')
    manifest = json.loads((target / 'package-manifest.json').read_text())
    assert manifest['productTools']['fabricctl']['platform'] == 'linux-amd64'
    assert manifest['productTools']['fabricctl']['runtime'] == 'native'
    assert (target / 'bin/fabricctl').stat().st_mode & 0o777 == 0o700
    monkeypatch.setattr(product, 'ROOT', target)
    monkeypatch.setattr(product.platform, 'system', lambda: 'Darwin')
    with pytest.raises(ValueError, match='Linux amd64'):
        product.product_tool('fabricctl')

    monkeypatch.setattr(product.platform, 'system', lambda: 'Linux')
    monkeypatch.setattr(product.platform, 'machine', lambda: 'x86_64')
    (target / 'bin/fabricctl').write_bytes(bytes(header) + b'tampered')
    with pytest.raises(ValueError, match='digest mismatch'):
        product.product_tool('fabricctl')
