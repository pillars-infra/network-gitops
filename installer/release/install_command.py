#!/usr/bin/env python3
"""Print a release-specific checked bootstrap command; no floating main execution."""
import hashlib,pathlib,shlex,sys
root=pathlib.Path(sys.argv[1]);tag=sys.argv[2]
assert tag.startswith('installer-v') and all(c.isalnum() or c in '._-' for c in tag)
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
url='https://github.com/pillars-infra/network-gitops/releases/download/'+tag+'/bootstrap.sh'
print('Candidate for Linux only. Supply your own complete-profile configuration (management or edge), kubeconfig and reviewed approval. Replace the example paths below. No SSH provisioning, public edge business test, or cross-cluster QUIC acceptance is implied.\n')
print('b=$(mktemp) && curl --proto \'=https\' --tlsv1.2 --fail --location '+shlex.quote(url)+' -o "$b" && printf \'%s  %s\\n\' '+sha(root/'bootstrap.sh')+' "$b" | sha256sum -c >/dev/null && sh "$b" --version '+shlex.quote(tag)+' --manifest-sha256 '+sha(root/'SHA256SUMS')+' --destination "$HOME/pillars-'+tag+'" -- install --kubeconfig "$HOME/.kube/config" --config ./pillars.json --state-dir "$HOME/.local/state/pillars" --approve')
