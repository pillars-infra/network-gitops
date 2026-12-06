#!/usr/bin/env python3
"""Print checked, fixed-release entrypoints for independent customer execution."""
import hashlib
from pathlib import Path
import re
import shlex
import sys

root, tag = Path(sys.argv[1]), sys.argv[2]
assert re.fullmatch(r'installer-v[a-zA-Z0-9._-]+', tag)
sha = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
url = 'https://github.com/pillars-infra/network-gitops/releases/download/' + tag + '/bootstrap.sh'
prefix = 'b=$(mktemp) && curl --proto \'=https\' --tlsv1.2 --fail --location ' + shlex.quote(url) + ' -o "$b" && printf \'%s  %s\\n\' ' + sha(root / 'bootstrap.sh') + ' "$b" | sha256sum -c >/dev/null && sh "$b" --version ' + shlex.quote(tag) + ' --manifest-sha256 ' + sha(root / 'SHA256SUMS')
print('Linux amd64/arm64 candidate. Use your own cluster identity, configuration, state and prepared artifact storage. No service-backend or Docker runtime is required. Verify release provenance or obtain these hashes from a trusted channel.\n')
print('New management/edge installation (explicit configuration and approval):')
print(prefix + ' --destination "$HOME/pillars-' + tag + '" -- install --kubeconfig "$HOME/.kube/config" --config ./pillars.json --state-dir "$HOME/.local/state/pillars" --approve\n')
print('Explicit legacy adoption: create and review a native plan first. Supply your own prepared signed artifact through adoption.json:')
print(prefix + ' --destination "$HOME/pillars-' + tag + '-adoption" --program adoption -- plan --kubeconfig "$HOME/.kube/config" --config ./adoption.json --state-dir "$HOME/.local/state/pillars-adoption" --receipt ./adoption-plan.json\n')
print('After reviewing the exact plan, replace REVIEWED_64_HEX_DIGEST and approve:')
print('"$HOME/pillars-' + tag + '-adoption/pillars-adoption" reconcile --kubeconfig "$HOME/.kube/config" --config ./adoption.json --state-dir "$HOME/.local/state/pillars-adoption" --receipt ./adoption-receipt.json --approve --expect-digest REVIEWED_64_HEX_DIGEST\n')
print('prepare-adoption-artifact.py is an optional independent build/CI preparation tool; it requires an explicitly pinned official cosign executable. Native execution requires neither Python nor cosign. SSH provisioning and public/cross-cluster business acceptance remain separately scoped.')

print('Complete independent migration: observe/plan/reconcile EVERY selected original component first, each with its own config/state and the same target UID. Combine ALL completed migrations in export-customer.json, then export and finalize ONCE for the target. A five-component stack requires all five before finalization; do not finalize the first component separately:')
print('"$HOME/pillars-' + tag + '-adoption/pillars-adoption" export-customer --config ./export-customer.json --kubeconfig "$HOME/.kube/config" --output-dir ./customer-baseline --receipt ./customer-export-receipt.json')
print('"$HOME/pillars-' + tag + '-adoption/pillars-adoption" finalize-plan --config ./customer-baseline/finalization.json --kubeconfig "$HOME/.kube/config" --state-dir "$HOME/.local/state/pillars-finalize" --receipt ./finalize-plan.json')
print('"$HOME/pillars-' + tag + '-adoption/pillars-adoption" finalize --config ./customer-baseline/finalization.json --kubeconfig "$HOME/.kube/config" --state-dir "$HOME/.local/state/pillars-finalize" --receipt ./finalize-receipt.json --approve --expect-digest REVIEWED_64_HEX_DIGEST\n')
print('Ordinary maintenance then uses pillars-installer plan/install with the generated "$HOME/.local/state/pillars-finalize/customer-config.json". Review each plan digest before install; no legacy contract/state is required by this mode. API identity plan/init and export-connections use explicit component mappings described in API_IDENTITIES.md and CUSTOMER.md.\n')
print('Install the three owner-native daily CLIs (edgectl, fabricctl, among); no Kubernetes identity or cluster apply is involved:')
print(prefix + ' --destination "$HOME/pillars-' + tag + '-tools" --program tools -- install\n')
print('Use "$HOME/pillars-' + tag + '-tools/bin/edgectl", fabricctl and among with your exported component connection files. Owner release references and both architecture hashes are in component-cli-lock.json; binaries are fetched from their owner releases, not rebuilt here.')

print('For an existing guarded-apply Fabric, use the separately pinned owner API2 artifact in component-cli-lock.json (fabricctl.apiArtifact), with access.readOnly=true; preserve the existing AdvancedFabric mode/applyEnabled. Render that exact chart into explicitly approved customer recipe additions and apply through the native customer engine. The unchanged management catalog retains its own earlier component commitments and is not this production API2 upgrade source.')
print('Owner API2 chart: https://github.com/pillars-infra/advanced-fabrics-core/releases/download/api-v0.1.0-candidate.2/fabric-api-0.1.0-candidate.2.tgz ; SHA256 0743b2da6c1a5b606dfc63fe8a2c6e522c7aeedc479f4a3035cbdcd821993c03 ; API image ghcr.io/pillars-infra/advanced-fabrics-core-api@sha256:e3f2dc40846eba449d19bddba3eba9398672ae8af5dec57661e04a87d0d4415c')
