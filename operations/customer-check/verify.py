"""Cold public delivery check on disposable hosted Linux runners only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

PINS = {name: sha for sha, name in (line.split() for line in
        Path(__file__).with_name('downloads.sha256').read_text().splitlines())}
CHARTS = {
    'public-edge-manager': ('public-edge-manager', '0.8.18', '0.8.19', 'regional-routing',
                            'enabled=true,records.managedEmpty=true'),
    'among-clusters': ('among-clusters', '0.3.37', '0.3.39', 'among-clusters',
                       'among-clusters-agent.clusterID=sample,among-clusters-agent.tenant=sample,'
                       'among-clusters-agent.trustDomain=sample.invalid,'
                       'among-clusters-agent.hubEndpoint=https://hub.sample.invalid'),
    'advanced-fabrics-core': ('advanced-fabric', '1.0.0-rc.17', '1.0.0-rc.18', 'advanced-fabric',
                              'advancedFabric.enabled=true'),
    'mihomos-cluster': ('mihomos-cluster', '0.1.2', '0.1.3', 'egress-fabric', ''),
}
INSTALLER = 'installer-v0.1.0-candidate.9'


def run(*args):
    return subprocess.check_output(args, text=True)


def fetch(url, name, sha=None):
    run('curl', '-qfsSL', '--proto', '=https', '--retry', '2', '--max-time', '180', url, '-o', name)
    data = Path(name).read_bytes()
    if not data or (sha and hashlib.sha256(data).hexdigest() != sha):
        raise ValueError('download integrity failure: ' + name)
    print('verified', name, flush=True)


def pull(images):
    if not images:
        raise ValueError('empty runtime inventory')
    for image in sorted(images):
        if not re.fullmatch(r'[a-z0-9][a-zA-Z0-9_./:@-]+', image):
            raise ValueError('invalid image reference')
        platform = 'linux/arm/v7' if '/routeros-authority@' in image else 'linux/amd64'
        run('docker', 'pull', '--platform', platform, image)
        print('pulled', image, flush=True)


def installer(url):
    fetch(url + 'SHA256SUMS', 'SHA256SUMS', PINS['SHA256SUMS'])
    images = set()
    for line in Path('SHA256SUMS').read_text().splitlines():
        sha, name = line.split()
        if name == 'profiles/lock.json':
            continue
        if Path(name).name != name:
            raise ValueError('invalid asset path')
        fetch(url + name, name, sha)
        if name.endswith('.json'):
            images.update(re.findall(r'[a-z0-9.-]+\.(?:io|com|run)/[\w./-]+@sha256:[a-f0-9]{64}',
                                     Path(name).read_text()))
    for tool in json.loads(Path('component-cli-lock.json').read_text())['tools']:
        for item in tool['platforms'].values():
            fetch('https://github.com/' + tool['repository'] + '/releases/download/' +
                  tool['release'] + '/' + item['asset'], item['asset'], item['sha256'])
    run('tar', 'xzf', 'profiles.tar.gz', 'profiles/lock.json')
    run('sha256sum', '-c', 'SHA256SUMS')
    # Newer installers reference the files each product publishes instead of carrying copies.
    for component in json.loads(Path('profiles/lock.json').read_text())['components']:
        name = component['componentId'] + '.bundle.json'
        if 'bundleUrl' in component and not Path(name).exists():
            fetch(component['bundleUrl'], name, component['bundleSha256'].removeprefix('sha256:'))
            images.update(re.findall(r'[a-z0-9.-]+\.(?:io|com|run)/[\w./-]+@sha256:[a-f0-9]{64}', Path(name).read_text()))
    run('tar', 'xzf', 'pillars-installer-linux-amd64.tar.gz', 'pillars-installer')
    run('./pillars-installer', '--help')
    pull(images)


def chart(repo):
    name, old, new, namespace, values = CHARTS[repo]
    release = 'https://github.com/pillars-infra/' + repo + '/releases/download/'
    plans = []
    images = set()
    for version in (old, new):
        package = name + '-' + version + '.tgz'
        base = release + 'v' + version + '/'
        if repo == 'mihomos-cluster':
            base = 'https://pillars-infra.github.io/mihomos-cluster/'
        fetch(base + package, package, PINS[package])
        if repo == 'among-clusters' and version == new:
            for component in ('agent', 'hub', 'headlamp'):
                asset = f'{name}-{component}-{version}.tgz'
                fetch(base + asset, asset, PINS[asset])
        flags = ['--namespace', namespace]
        if repo == 'mihomos-cluster' and version == old:
            flags.extend(['--set-string', 'telemetry.image=docker.io/library/python:3.12-alpine@sha256:bc21b0346f531d55bcf3759f1f03df668fa0f0ba6bb1f5fa50f395f9dd680ea7'])
        if values:
            flags.extend(['--set', values])
        if repo == 'among-clusters' and version == old:
            flags.extend(['--set', 'among-clusters-agent.image.digest=sha256:7bb692d733b106e7bddbc3d428c68625b53b180dfd6a58c051efc0ff88193814'])
        rendered = run('helm', 'template', 'customer', package, *flags)
        found = re.findall(r'(?m)^\s*image:\s*"?([^"\s]+)', rendered)
        if not found:
            raise ValueError('no workload rendered: ' + package)
        images.update(found)
        plans.append([package, *flags])
    if repo == 'public-edge-manager':
        manifest = 'release-manifest.json'
        fetch(base + manifest, manifest, PINS[manifest])
        images.update(x['reference'] for x in json.loads(Path(manifest).read_text())['artifacts']
                      if x['id'].endswith('-image'))
    # No installation or upgrade is attempted until every required download succeeds.
    pull(images)
    if not shutil.which('kind'):
        run('go', 'install', 'sigs.k8s.io/kind@v0.30.0')
        os.environ['PATH'] += ':' + os.environ['HOME'] + '/go/bin'
    cluster = 'check-' + repo
    run('kind', 'create', 'cluster', '--name', cluster, '--wait', '120s')
    if run('kubectl', 'config', 'current-context').strip() != 'kind-' + cluster:
        raise RuntimeError('disposable cluster required')
    run('helm', 'install', 'customer', *plans[0], '--create-namespace')
    mode = ['--server-side=false'] if repo == 'among-clusters' else []
    run('helm', 'upgrade', 'customer', *plans[1], *mode)
    run('helm', 'rollback', 'customer', '1', '-n', namespace)
    history = json.loads(run('helm', 'history', 'customer', '-n', namespace, '-o', 'json'))
    if ([h['chart'] for h in history] != [name + '-' + v for v in (old, new, old)]
            or history[-1]['status'] != 'deployed'):
        raise RuntimeError('release recovery not confirmed')
    run('kind', 'delete', 'cluster', '--name', cluster)
    print('Helm revisions verified', old, new, old)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('repo', choices=[*CHARTS, 'network-gitops'])
    repo = parser.parse_args().repo
    if os.getenv('GITHUB_ACTIONS') != 'true' or os.getenv('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('requires disposable GitHub-hosted runner')
    with tempfile.TemporaryDirectory() as home:
        path = os.environ['PATH']
        os.environ.clear()
        os.environ.update(PATH=path, HOME=home, DOCKER_CONFIG=home + '/docker', KUBECONFIG=home + '/config')
        os.chdir(home)
        tag = INSTALLER if repo == 'network-gitops' else 'v' + CHARTS[repo][2]
        fetch('https://codeload.github.com/pillars-infra/' + repo + '/tar.gz/refs/tags/' + tag, 'source.tgz')
        run('tar', 'tzf', 'source.tgz')
        if repo == 'network-gitops':
            installer('https://github.com/pillars-infra/network-gitops/releases/download/' + tag + '/')
        else:
            chart(repo)
