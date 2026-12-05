#!/usr/bin/env python3
"""Package and operate customer-owned network installations without platform APIs."""
import argparse
import gzip
import hashlib
import io
import json
import os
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

PRODUCT_TOOLS = {'among': 'amongctl', 'advfab': 'advfab'}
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
    for declaration in tools or []:
        name, expected, source = declaration.split('=', 2)
        if name not in PRODUCT_TOOLS.values() or len(expected) != 64:
            raise ValueError('unsupported product CLI or digest')
        data = Path(source).read_bytes()
        destination = 'bin/' + name + '.py'
        if destination in files or digest(data) != expected:
            raise ValueError('product CLI digest mismatch or duplicate')
        files[destination] = data
    manifest = {'version': 1, 'kind': 'CustomerNetworkPackage',
                'files': {name: 'sha256:' + digest(data) for name, data in sorted(files.items())},
                'functionalVerification': 'unverified'}
    files['package-manifest.json'] = (json.dumps(manifest, sort_keys=True, indent=2) + '\n').encode()
    archive = io.BytesIO()
    with gzip.GzipFile(fileobj=archive, mode='wb', mtime=0, filename='') as compressed:
        with tarfile.open(fileobj=compressed, mode='w') as tar:
            for name, data in sorted(files.items()):
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                entry.mode = 0o700 if name == 'network-product' else 0o600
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


def doctor():
    result = {'version': 1, 'package': package_check(), 'pythonSupported': sys.version_info >= (3, 10),
              'yamlVersion': yaml.__version__, 'tools': {}, 'clusterContacted': False,
              'functionalVerification': 'unverified',
              'productTools': {name: {'binary': binary, 'available': bool(shutil.which(binary))}
                               for name, binary in PRODUCT_TOOLS.items()}}
    for name, binary in PRODUCT_TOOLS.items():
        bundled = ROOT / 'bin' / (binary + '.py')
        if bundled.is_file():
            result['productTools'][name] = {'binary': binary, 'available': True, 'source': 'verified-package'}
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


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='action', required=True)
    packer = sub.add_parser('pack', help='build a private deterministic offline chart/runtime package')
    packer.add_argument('--config', type=Path, required=True)
    packer.add_argument('--output', type=Path, required=True)
    packer.add_argument('--tool', action='append', default=[], metavar='NAME=SHA256=PATH',
                        help='vendor a separately reviewed amongctl or advfab Python script with its accepted digest')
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
        bundled = ROOT / 'bin' / (binary + '.py')
        if bundled.is_file():
            try:
                package_check()
            except (ValueError, OSError, KeyError):
                p.exit(1, 'Package integrity check failed.\n')
            os.execv(sys.executable, [sys.executable, str(bundled), *sys.argv[2:]])
        location = shutil.which(binary)
        if not location:
            p.exit(1, binary + ' is not installed; install a reviewed pinned product CLI separately.\n')
        os.execv(location, [location, *sys.argv[2:]])
    # Preserve the installer's own parser/help for all delegated options.
    if len(sys.argv) > 1 and sys.argv[1] in ('prepare', 'apply'):
        try:
            package_check()
        except (ValueError, OSError, KeyError):
            p.exit(1, 'Package integrity check failed.\n')
        os.execv(sys.executable, [sys.executable, str(ROOT / 'operations/releases/customer_install.py'), *sys.argv[1:]])
    args = p.parse_args()
    try:
        if args.action == 'edge':
            forwarded = args.arguments[1:] if args.arguments[:1] == ['--'] else args.arguments
            if not forwarded:
                p.error('edge requires edgectl arguments after --')
            os.execvp('kubectl', ['kubectl', '--kubeconfig', str(args.kubeconfig), '--context', args.context,
                                  '-n', args.namespace, 'exec', 'deployment/' + args.deployment,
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
