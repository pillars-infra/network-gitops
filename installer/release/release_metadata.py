#!/usr/bin/env python3
"""Bind the same-source release tuple and manifest without a floating reference."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tarfile
from prepare_clis import checked as checked_clis, render as render_clis

PROGRAMS = ('installer', 'task', 'adoption')
ARCHITECTURES = ('amd64', 'arm64')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_metadata(root, release, source, source_lock):
    root, source_lock = Path(root), Path(source_lock)
    if not re.fullmatch(r'installer-v[a-zA-Z0-9._-]+', release) or not re.fullmatch(r'[0-9a-f]{40}', source):
        raise ValueError('fixed release and source commit required')
    native = []
    for program in PROGRAMS:
        for architecture in ARCHITECTURES:
            name = 'pillars-' + program + '-linux-' + architecture + '.tar.gz'
            path = root / name
            with tarfile.open(path, 'r:gz') as archive:
                members = archive.getmembers()
                if sorted(x.name for x in members) != ['LICENSE', 'pillars-' + program] or any(not x.isfile() for x in members):
                    raise ValueError('unexpected native archive members: ' + name)
                executable = next(x for x in members if x.name == 'pillars-' + program)
                header = archive.extractfile(executable).read(64)
                if header[:6] != b'\x7fELF\x02\x01' or len(header) != 64 or int.from_bytes(header[18:20], 'little') != {'amd64': 62, 'arm64': 183}[architecture]:
                    raise ValueError('native ELF architecture mismatch: ' + name)
            native.append({'program': 'pillars-' + program, 'os': 'linux', 'architecture': architecture, 'asset': name, 'sha256': sha(path)})
    images = {}
    for program in ('installer', 'task'):
        digest = (root / (program + '.digest')).read_text().strip()
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
            raise ValueError('exact merged image digest required')
        images[program + 'Image'] = 'ghcr.io/pillars-infra/pillars-' + program + '@' + digest
    lock = json.loads((root / 'profiles/lock.json').read_text())
    if lock.get('releaseId') != release or lock.get('taskImage') != images['taskImage'] or lock.get('localOnly') is not False:
        raise ValueError('catalog release/image tuple differs from native release')
    profile_files = {str(path.relative_to(root)): path.read_bytes() for path in (root / 'profiles').rglob('*') if path.is_file()}
    with tarfile.open(root / 'profiles.tar.gz', 'r:gz') as archive:
        members = archive.getmembers()
        if any(not (member.isfile() or member.isdir()) for member in members):
            raise ValueError('profile archive contains links or special files')
        files = [member for member in members if member.isfile()]
        if len(files) != len(profile_files) or {member.name for member in files} != set(profile_files):
            raise ValueError('profile archive differs from catalog files')
        if any(archive.extractfile(member).read() != profile_files[member.name] for member in files):
            raise ValueError('profile archive content differs from catalog files')
    source_metadata = json.loads(source_lock.read_text())
    source_metadata.update({'sourceTemplateCandidate': source_metadata.get('candidate'), 'sourceTemplateSHA256': sha(source_lock),
                            'candidate': release, 'installerCoreCommit': source, 'releaseSourceCommit': source})
    (root / 'catalog-source.json').write_text(json.dumps(source_metadata, indent=2) + '\n')
    cli_lock = checked_clis(json.loads((root / 'component-cli-lock.json').read_text()))
    if (root / 'cli-install.sh').read_text() != render_clis(cli_lock):
        raise ValueError('CLI installer differs from reviewed owner lock')
    metadata = {'schemaVersion': 1, 'sourceCommit': source, 'release': release, **images,
                'nativeAssets': native, 'adoptionProfile': 'legacy-adoption', 'customerProfile': 'customer',
                'dailyCLIs': {'lockAsset': 'component-cli-lock.json', 'lockSHA256': sha(root / 'component-cli-lock.json'), 'installerAsset': 'cli-install.sh', 'names': [tool['name'] for tool in cli_lock['tools']]}, 'catalogSHA256': sha(root / 'profiles/lock.json'),
                'scope': 'management, edge and explicit legacy adoption candidates; acceptance remains separately scoped',
                'customerArtifacts': {tool['name']:tool['apiArtifact'] for tool in cli_lock['tools'] if 'apiArtifact' in tool},
                'customerAuthority': 'customer-owned cluster identity, configuration and prepared artifact storage; no service-backend dependency'}
    (root / 'release.json').write_text(json.dumps(metadata, indent=2) + '\n')
    names = [x['asset'] for x in native] + ['profiles.tar.gz', 'bootstrap.sh', 'installer.openapi.json', 'LICENSE',
             'release.json', 'catalog-source.json', 'prepare-adoption-artifact.py', 'component-cli-lock.json', 'cli-install.sh', 'CUSTOMER.md', 'API_IDENTITIES.md', 'profiles/lock.json']
    sums = [(name, root / name) for name in names]
    sums.extend((path.name, path) for path in sorted((root / 'profiles').glob('*.bundle.json')))
    if len({name for name, _ in sums}) != len(sums):
        raise ValueError('duplicate release asset name')
    (root / 'SHA256SUMS').write_text(''.join(sha(path) + '  ' + name + '\n' for name, path in sums))
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--release', required=True)
    parser.add_argument('--source', required=True)
    parser.add_argument('--catalog-source', type=Path, required=True)
    args = parser.parse_args()
    write_metadata(args.root, args.release, args.source, args.catalog_source)


if __name__ == '__main__':
    main()
