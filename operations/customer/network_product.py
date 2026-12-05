#!/usr/bin/env python3
"""Package and operate customer-owned network installations without platform APIs."""
import argparse
import ast
import gzip
import hashlib
import io
import json
import os
import platform
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'operations/releases'))
from chart_inputs import fetch_chart
import yaml

PRODUCT_TOOLS = {'among': 'amongctl', 'fabricctl': 'fabricctl', 'advfab': 'fabricctl', 'edgectl': 'edgectl'}
TOOL_NAMES = {'amongctl', 'fabricctl', 'advfab', 'edgectl'}
class UnsupportedPlatform(ValueError):
    pass


RUNTIME = ('chart_inputs.py', 'customer_install.py', 'customer_helm.py', 'unified_bundle.py')
LAUNCHER = '''#!/bin/sh
set -eu
PRODUCT_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec "${NETWORK_PRODUCT_PYTHON:-python3}" "$PRODUCT_ROOT/operations/customer/network_product.py" "$@"
'''


def digest(data):
    return hashlib.sha256(data).hexdigest()


def private_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def pack(config, output, tools=None):
    config = config.resolve()
    spec = yaml.safe_load(config.read_text())
    # Acquisition authenticates through Helm's existing credential store. Only
    # the verified chart bytes and explicit customer configuration are included.
    with tempfile.TemporaryDirectory(prefix='network-product-pack-') as td:
        chart = fetch_chart(spec['installation'], {'chart': spec['chart']}, Path(td), config.parent)
        chart_bytes = chart.read_bytes()
    spec['chart'] = {'path': 'charts/product.tgz', 'sha256': digest(chart_bytes)}
    files = {'customer.yaml': yaml.safe_dump(spec, sort_keys=True).encode(),
             'charts/product.tgz': chart_bytes,
             'network-product': LAUNCHER.encode(),
             'requirements.txt': b'PyYAML==6.0.3\n',
             'operations/customer/network_product.py': Path(__file__).read_bytes()}
    for name in RUNTIME:
        files['operations/releases/' + name] = (ROOT / 'operations/releases' / name).read_bytes()
    vendored = set()
    tool_metadata = {}
    for declaration in tools or []:
        name, expected, source = declaration.split('=', 2)
        if name not in TOOL_NAMES or len(expected) != 64:
            raise ValueError('unsupported product CLI or digest')
        data = Path(source).read_bytes()
        family = 'fabricctl' if name == 'advfab' else name
        if family in vendored:
            raise ValueError('duplicate product CLI or compatibility alias')
        vendored.add(family)
        native = data.startswith(b'\x7fELF')
        if native and (len(data) < 20 or data[4:6] != b'\x02\x01' or int.from_bytes(data[18:20], 'little') != 62):
            raise ValueError('only Linux amd64 ELF product CLIs are currently supported')
        if not native:
            try:
                tree = ast.parse(data)
            except (SyntaxError, UnicodeError, ValueError) as exc:
                raise ValueError('product CLI must be Linux amd64 ELF or a valid Python reference') from exc
        if name == 'advfab' and not native:
            if any(isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '__network_product_delegate__' for t in node.targets) for node in tree.body):
                raise ValueError('vendor cli/fabricctl.py using --tool fabricctl=SHA256=PATH; advfab is a compatibility wrapper')
        destination = 'bin/' + name + ('' if native else '.py')
        tool_metadata[name] = {'path': destination, 'runtime': 'native' if native else 'python-reference',
                               'platform': 'linux-amd64' if native else 'python3',
                               'libc': 'dynamic; customer must verify host compatibility' if native else None}
        if destination in files or digest(data) != expected:
            raise ValueError('product CLI digest mismatch or duplicate')
        files[destination] = data
    manifest = {'version': 1, 'kind': 'CustomerNetworkPackage',
                'productTools': tool_metadata,
                'files': {name: 'sha256:' + digest(data) for name, data in sorted(files.items())},
                'functionalVerification': 'unverified'}
    files['package-manifest.json'] = (json.dumps(manifest, sort_keys=True, indent=2) + '\n').encode()
    archive = io.BytesIO()
    with gzip.GzipFile(fileobj=archive, mode='wb', mtime=0, filename='') as compressed:
        with tarfile.open(fileobj=compressed, mode='w') as tar:
            for name, data in sorted(files.items()):
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                entry.mode = 0o700 if name == 'network-product' or (name.startswith('bin/') and not name.endswith('.py')) else 0o600
                entry.mtime = 0
                tar.addfile(entry, io.BytesIO(data))
    payload = archive.getvalue()
    private_write(output, payload)
    private_write(output.with_suffix(output.suffix + '.sha256'), (digest(payload) + '  ' + output.name + '\n').encode())
    print(json.dumps({'packageDigest': 'sha256:' + digest(payload), 'files': len(files), 'functionalVerification': 'unverified'}))


def package_check():
    manifest_path = ROOT / 'package-manifest.json'
    if not manifest_path.exists():
        return 'source-checkout'
    manifest = json.loads(manifest_path.read_text())
    for name, expected in manifest['files'].items():
        path = ROOT / name
        if path.is_symlink() or not path.is_file() or 'sha256:' + digest(path.read_bytes()) != expected:
            raise ValueError('package file digest mismatch')
    return 'verified'


def product_tool(binary):
    package_check()
    names = ('fabricctl', 'advfab') if binary == 'fabricctl' else (binary,)
    manifest_path = ROOT / 'package-manifest.json'
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
    for candidate in names:
        for suffix in ('', '.py'):
            relative = 'bin/' + candidate + suffix
            bundled = ROOT / relative
            if not bundled.exists():
                continue
            if manifest is not None and relative not in manifest['files']:
                raise ValueError('bundled product CLI is absent from package manifest')
            if not suffix:
                if platform.system() != 'Linux' or platform.machine() not in ('x86_64', 'amd64'):
                    raise UnsupportedPlatform('Unsupported platform: this bundled product CLI requires Linux amd64 and compatible glibc; select a matching package')
                return [str(bundled)], 'verified-package' if manifest else 'source-checkout'
            return [sys.executable, str(bundled)], 'verified-package' if manifest else 'source-checkout'
    for candidate in names:
        location = shutil.which(candidate)
        if location:
            return [location], 'PATH'
    return None, None


def doctor():
    result = {'version': 1, 'package': package_check(), 'pythonSupported': sys.version_info >= (3, 10),
              'yamlVersion': yaml.__version__, 'tools': {}, 'clusterContacted': False,
              'functionalVerification': 'unverified',
              'productTools': {name: {'binary': binary, 'available': bool(shutil.which(binary))}
                               for name, binary in PRODUCT_TOOLS.items()}}
    for name, binary in PRODUCT_TOOLS.items():
        command, source = product_tool(binary)
        manifest_path = ROOT / 'package-manifest.json'
        metadata = json.loads(manifest_path.read_text()).get('productTools', {}) if manifest_path.exists() else {}
        selected = next((v for v in metadata.values() if command and str(ROOT / v['path']) == command[-1]),
                        {'platform': 'unknown', 'runtime': 'unknown'})
        result['productTools'][name] = {'binary': binary, 'available': command is not None, 'source': source,
                                        'resolved': command[-1] if command else None, 'runtimeMetadata': selected}
    for name, args in [('kubectl', ['version', '--client', '-o', 'json']), ('helm', ['version', '--short'])]:
        location = shutil.which(name)
        if not location:
            result['tools'][name] = {'available': False}
            continue
        p = subprocess.run([location, *args], capture_output=True, text=True, timeout=20)
        result['tools'][name] = {'available': p.returncode == 0, 'version': p.stdout.strip()}
    print(json.dumps(result))
    return 0 if result['pythonSupported'] and all(x['available'] for x in result['tools'].values()) else 1


def evidence(directory, output):
    # Archive indexing is deliberately content-blind. Operators retain raw
    # artifacts in their own storage and publish only reviewed summaries.
    if output.resolve().is_relative_to(directory.resolve()):
        raise ValueError('evidence index must be outside the indexed directory')
    files = {}
    for path in sorted(directory.rglob('*')):
        if path.is_symlink():
            raise ValueError('evidence symlinks are refused')
        if path.is_file():
            files[str(path.relative_to(directory))] = {'sha256': digest(path.read_bytes()), 'bytes': path.stat().st_size}
    if not files:
        raise ValueError('evidence directory is empty')
    private_write(output, (json.dumps({'version': 1, 'files': files, 'functionalVerification': 'unverified'}, indent=2) + '\n').encode())
    print(json.dumps({'indexedFiles': len(files), 'indexDigest': 'sha256:' + digest(output.read_bytes())}))



def install(args):
    """Prepare/apply in one authorized invocation; retain the exact plan for replay."""
    package_check()
    if not args.context or args.context.startswith('-'):
        raise ValueError('invalid explicit context')
    args.kubeconfig = args.kubeconfig.resolve()
    if args.directory.is_symlink():
        raise ValueError('installation directory must not be a symlink')
    directory = args.directory.resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    lock = directory / '.install-lock'
    descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        install_locked(args, directory)
    finally:
        lock.unlink()


def install_locked(args, directory):
    plan, receipt, state_path = (directory / name for name in ('plan.json', 'receipt.json', 'installation.json'))
    if any(path.is_symlink() for path in (plan, receipt, state_path)):
        raise ValueError('installation artifact symlinks are refused')
    inputs = {'version': 1, 'driver': args.driver, 'context': args.context,
              'configDigest': 'sha256:' + digest(args.config.read_bytes())}
    replay = state_path.exists()
    if replay:
        state = json.loads(state_path.read_text())
        if any(state.get(key) != value for key, value in inputs.items()):
            raise ValueError('changed installation inputs require a new evidence directory')
        if state.get('planDigest') != 'sha256:' + digest(plan.read_bytes()):
            raise ValueError('stored installation plan digest changed')
    else:
        if plan.exists() or receipt.exists():
            raise ValueError('existing installation artifacts require their original state record')
        command = [sys.executable, str(ROOT / 'operations/releases/customer_install.py'), 'prepare',
                   '--driver', args.driver, '--kubeconfig', str(args.kubeconfig), '--context', args.context,
                   '--config', str(args.config), '--plan', str(plan)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=600)
        private_write(directory / 'prepare.log', (result.stdout + result.stderr).encode())
        if result.returncode:
            raise ValueError('preparation failed; inspect private plan diagnostics')
        if inputs['configDigest'] != 'sha256:' + digest(args.config.read_bytes()):
            raise ValueError('configuration changed during preparation')
        state = {**inputs, 'planDigest': 'sha256:' + digest(plan.read_bytes())}
        private_write(state_path, (json.dumps(state, sort_keys=True, indent=2) + '\n').encode())
    if not args.apply:
        print(json.dumps({'mode': 'preview', 'planDigest': state['planDigest'],
                          'clusterMutation': False, 'functionalVerification': 'unverified'}))
        return
    command = [sys.executable, str(ROOT / 'operations/releases/customer_install.py'), 'apply',
               '--driver', args.driver, '--kubeconfig', str(args.kubeconfig), '--context', args.context,
               '--plan', str(plan), '--digest', state['planDigest'], '--receipt', str(receipt)]
    if args.bootstrap:
        command.append('--bootstrap')
    result = subprocess.run(command, capture_output=True, text=True, timeout=600)
    private_write(directory / 'apply.log', (result.stdout + result.stderr).encode())
    if result.returncode:
        raise ValueError('delivery failed or partial; inspect private receipt and diagnostics')
    print(json.dumps({'mode': 'install', 'reusedPlan': replay, 'receipt': json.loads(receipt.read_text())}))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='action', required=True)
    packer = sub.add_parser('pack', help='build a private deterministic offline chart/runtime package')
    packer.add_argument('--config', type=Path, required=True)
    packer.add_argument('--output', type=Path, required=True)
    packer.add_argument('--tool', action='append', default=[], metavar='NAME=SHA256=PATH',
                        help='vendor a reviewed amongctl, fabricctl or edgectl Linux amd64 binary (or Python reference) with its accepted digest')
    installer = sub.add_parser('install', help='prepare and optionally apply in one invocation; retain exact plan for replay')
    installer.add_argument('--config', type=Path, required=True)
    installer.add_argument('--kubeconfig', type=Path, required=True)
    installer.add_argument('--context', required=True)
    installer.add_argument('--driver', choices=('ssa', 'helm'), default='ssa')
    installer.add_argument('--directory', type=Path, required=True, help='private evidence directory, reused only for identical inputs')
    installer.add_argument('--bootstrap', action='store_true')
    mode = installer.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true', help='authorize delivery of the plan prepared in this invocation')
    mode.add_argument('--preview', action='store_true', help='prepare only (default), without cluster mutation')
    sub.add_parser('doctor', help='check local dependencies and package integrity; no cluster writes or access')
    index = sub.add_parser('evidence', help='index private regression evidence without copying its contents')
    index.add_argument('--directory', type=Path, required=True)
    index.add_argument('--output', type=Path, required=True)
    edge = sub.add_parser('edge', help='execute edgectl in the customer-selected in-cluster CLI Deployment')
    edge.add_argument('--kubeconfig', type=Path, required=True)
    edge.add_argument('--context', required=True)
    edge.add_argument('--namespace', required=True)
    edge.add_argument('--deployment', required=True)
    edge.add_argument('arguments', nargs=argparse.REMAINDER)
    for name, binary in PRODUCT_TOOLS.items():
        delegated = sub.add_parser(name, add_help=False, help='forward daily operations to independently installed ' + binary)
        delegated.add_argument('arguments', nargs=argparse.REMAINDER)
    for action in ('prepare', 'apply'):
        delegate = sub.add_parser(action, add_help=False, help='use the existing identity-bound installer (' + action + ')')
        delegate.add_argument('arguments', nargs=argparse.REMAINDER)
    # Product binaries own their auth, policy, flags and versioned lifecycle.
    if len(sys.argv) > 1 and sys.argv[1] in PRODUCT_TOOLS:
        binary = PRODUCT_TOOLS[sys.argv[1]]
        try:
            command, _ = product_tool(binary)
        except UnsupportedPlatform as exc:
            p.exit(1, str(exc) + '\n')
        except (ValueError, OSError, KeyError):
            p.exit(1, 'Package integrity check failed.\n')
        if command is None:
            p.exit(1, binary + ' is not installed; install a reviewed pinned product CLI separately.\n')
        os.execv(command[0], [*command, *sys.argv[2:]])
    # Preserve the installer's own parser/help for all delegated options.
    if len(sys.argv) > 1 and sys.argv[1] in ('prepare', 'apply'):
        try:
            package_check()
        except (ValueError, OSError, KeyError):
            p.exit(1, 'Package integrity check failed.\n')
        os.execv(sys.executable, [sys.executable, str(ROOT / 'operations/releases/customer_install.py'), *sys.argv[1:]])
    args = p.parse_args()
    try:
        if args.action == 'install':
            install(args)
        elif args.action == 'edge':
            if not args.context or args.context.startswith('-'):
                raise ValueError('invalid explicit context')
            for name in (args.namespace, args.deployment):
                if len(name) > 63 or not re.fullmatch(r'[a-z0-9](?:[-a-z0-9]*[a-z0-9])?', name):
                    raise ValueError('invalid namespace or deployment name')
            forwarded = args.arguments[1:] if args.arguments[:1] == ['--'] else args.arguments
            if not forwarded:
                p.error('edge requires edgectl arguments after --')
            os.execvp('kubectl', ['kubectl', '--kubeconfig=' + str(args.kubeconfig.resolve()), '--context=' + args.context,
                                  '--namespace=' + args.namespace, 'exec', 'deployment/' + args.deployment,
                                  '--', 'python3', '-m', 'public_edge_manager.edgectl', *forwarded])
        elif args.action == 'pack':
            pack(args.config, args.output, args.tool)
        elif args.action == 'doctor':
            raise SystemExit(doctor())
        else:
            evidence(args.directory, args.output)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        p.exit(1, 'Product operation stopped; check private inputs, pinned artifacts and local dependencies.\n')


if __name__ == '__main__':
    main()
