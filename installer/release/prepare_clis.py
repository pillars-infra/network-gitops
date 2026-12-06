#!/usr/bin/env python3
"""Render a shell-only installer for reviewed owner-native CLI release assets."""
import argparse
import json
from pathlib import Path
import re
import shlex

OWNERS = {'fabricctl':'pillars-infra/advanced-fabrics-core', 'edgectl':'pillars-infra/public-edge-manager', 'among':'pillars-infra/among-clusters'}


def checked(lock):
    if lock.get('schemaVersion') != 1 or len(lock.get('tools', [])) != 3:
        raise ValueError('complete three-owner CLI lock required')
    if {tool.get('name') for tool in lock['tools']} != set(OWNERS):
        raise ValueError('exact native CLI set required')
    for tool in lock['tools']:
        if tool['repository'] != OWNERS[tool['name']] or not re.fullmatch(r'api-v[a-zA-Z0-9._-]+', tool['release']):
            raise ValueError('reviewed owner and fixed release required')
        if not re.fullmatch(r'[0-9a-f]{40}', tool['sourceCommit']):
            raise ValueError('reviewed source commit required')
        for key in ['manifestSHA256', 'checksumsSHA256', 'licenseSHA256']:
            if not re.fullmatch(r'[0-9a-f]{64}', tool[key]):
                raise ValueError('reviewed owner manifest/license commitments required')
        if set(tool['platforms']) != {'amd64', 'arm64'}:
            raise ValueError('both native architectures required')
        for arch, item in tool['platforms'].items():
            if item['asset'] != tool['name'] + '-linux-' + arch or not re.fullmatch(r'[0-9a-f]{64}', item['sha256']):
                raise ValueError('fixed native asset and digest required')
    return lock


def render(lock):
    checked(lock)
    lines = ['#!/bin/sh', '# Owner binaries retain their own source, release and protocol. No Python runtime.',
             'set -eu', 'fail() { printf \'%s\\n\' "$*" >&2; exit 1; }',
             '[ "$#" -eq 2 ] && [ "$1" = --destination ] || fail \'usage: cli-install.sh --destination NEW_DIR\'',
             'destination=$2', '[ "$(uname -s)" = Linux ] || fail \'native CLIs support Linux only\'',
             'case "$(uname -m)" in x86_64) arch=amd64;; aarch64|arm64) arch=arm64;; *) fail \'unsupported architecture\';; esac',
             'umask 077', 'mkdir -m 700 "$destination" || fail \'destination must be new; refusing overwrite\'',
             'destination=$(cd "$destination" && pwd -P)',
             'fetch() { curl --proto \'=https\' --tlsv1.2 --fail --location --silent --show-error "$1" -o "$2"; printf \'%s  %s\\n\' "$3" "$2" | sha256sum -c >/dev/null || fail \'owner asset SHA256 mismatch\'; }']
    for tool in lock['tools']:
        name = tool['name']
        base = 'https://github.com/' + tool['repository'] + '/releases/download/' + tool['release']
        lines.extend(['case "$arch" in',
                      ' amd64) digest=' + tool['platforms']['amd64']['sha256'] + ';;',
                      ' arm64) digest=' + tool['platforms']['arm64']['sha256'] + ';;', 'esac',
                      'fetch ' + shlex.quote(base + '/' + name + '-linux-') + '"$arch" "$destination/' + name + '" "$digest"',
                      'fetch ' + shlex.quote(base + '/LICENSE') + ' "$destination/' + name + '.LICENSE" ' + tool['licenseSHA256'],
                      'chmod 700 "$destination/' + name + '"',
                      '"$destination/' + name + '" --help >/dev/null',
                      "printf '%s\\n' " + shlex.quote('Installed ' + name + ' from ' + tool['repository'] + '@' + tool['release'])])
    lines.append('printf \'%s\\n\' "Native CLI directory: $destination"')
    return '\n'.join(lines) + '\n'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lock', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args=parser.parse_args()
    text=render(json.loads(args.lock.read_text()))
    if args.output.exists():
        raise ValueError('installer output must be new')
    args.output.write_text(text)


if __name__ == '__main__':
    main()
