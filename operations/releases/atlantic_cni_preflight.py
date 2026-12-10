#!/usr/bin/env python3
"""Fail closed on effective CNI paths and HostPort dependencies before maintenance.

Run on every target node. Runtime info includes containerd defaults and imported
configuration; a missing CNI section in config.toml is not proof of the paths.
Only bounded pass/fail diagnostics are emitted (never raw runtime info).
"""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess


def validate_runtime(info, conf_dir, bin_dir, installed=False):
    cni = info.get('config', {}).get('cni', {})
    directories = cni.get('binDirs') or [cni.get('binDir')]
    if cni.get('confDir') != conf_dir or bin_dir not in directories:
        raise ValueError('effective CNI paths differ from reviewed values')
    plugin = Path(bin_dir) / 'portmap'
    if not plugin.is_file() or not os.access(plugin, os.X_OK):
        raise ValueError('portmap executable is missing or dangling')
    if installed:
        config = json.loads((Path(conf_dir) / '05-cilium.conflist').read_text())
        plugins = config.get('plugins', [])
        if [p.get('type') for p in plugins] != ['cilium-cni', 'portmap']:
            raise ValueError('installed CNI chain does not support HostPort')
        if plugins[1].get('capabilities', {}).get('portMappings') is not True:
            raise ValueError('port mapping capability is disabled')
        networks = info.get('cniconfig', {}).get('Networks', [])
        loaded = [p.get('Network', {}).get('type') for n in networks
                  for p in n.get('Config', {}).get('Plugins', [])]
        if 'portmap' not in loaded:
            raise ValueError('runtime has not loaded the portmap chain')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--conf-dir', default='/etc/cni/net.d')
    parser.add_argument('--bin-dir', default='/opt/cni/bin')
    parser.add_argument('--installed', action='store_true')
    parser.add_argument('--probe', action='append', default=[], metavar='HOST:TCP_PORT')
    args = parser.parse_args()
    try:
        result = subprocess.run(['k3s', 'crictl', 'info'], check=True,
                                capture_output=True, text=True, timeout=20)
        validate_runtime(json.loads(result.stdout), args.conf_dir, args.bin_dir, args.installed)
        subprocess.run([str(Path(args.bin_dir) / 'portmap')],
                       env={**os.environ, 'CNI_COMMAND': 'VERSION'},
                       check=True, capture_output=True, timeout=10)
        for probe in args.probe:
            host, port = probe.rsplit(':', 1)
            with socket.create_connection((host, int(port)), timeout=5):
                pass
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        # Subprocess output and remote endpoints belong in private evidence.
        message = str(error) if isinstance(error, ValueError) else type(error).__name__
        raise SystemExit('CNI readiness gate failed: ' + message) from None
    print('CNI readiness gate passed')


if __name__ == '__main__':
    main()
