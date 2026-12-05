#!/usr/bin/env python3
"""Cheap release boundary checks before expensive native builds."""
import pathlib,re,subprocess
root=pathlib.Path(__file__).resolve().parents[2]
w=(root/'.github/workflows/installer-candidate.yaml').read_text()
for action in re.findall(r'uses:\s*([^\s]+)',w):assert re.fullmatch(r'[\w./-]+@[0-9a-f]{40}',action),action
assert 'setup-qemu' not in w and 'ubuntu-24.04-arm' in w,'native runners required'
assert 'installer-v*' in w and 'workflow-failure' in w
s=(root/'installer/release/bootstrap.sh').read_text();assert 'raw.githubusercontent.com' not in s and 'manifest-sha256' in s
subprocess.run(['sh','-n',str(root/'installer/release/bootstrap.sh')],check=True)
print('candidate source boundaries passed')
