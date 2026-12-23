#!/usr/bin/env bash
# Installs the outside-computers profile on an empty cluster, then uses it as people would.
# Use: outside_computers.sh INSTALLER_BINARY   (needs kind, kubectl, docker, jq, curl)
set -euo pipefail
installer=$(realpath "$1")
here=$(cd "$(dirname "$0")" && pwd)
release=$here/../release
work=$(mktemp -d)
children=()
finish() {
  status=$?
  if [ $status -ne 0 ]; then
    kubectl get pods -A -o wide || true
    kubectl -n outside describe pods | tail -n 40 || true
    kubectl -n outside logs deploy/outside-computers-relay --all-containers --tail=30 || true
    tail -n 20 "$work"/*.log || true
  fi
  for child in "${children[@]}"; do kill "$child" 2>/dev/null || true; done
  kind delete cluster --name outside >/dev/null 2>&1 || true
  rm -rf "$work"
  exit $status
}
trap finish EXIT
step() { printf '\n== %s\n' "$*"; }
retry() { for _ in $(seq 60); do if "$@"; then return 0; fi; sleep 2; done; echo "gave up: $*"; return 1; }

step "an empty cluster without a network"
export KUBECONFIG=$work/kubeconfig
kind create cluster --name outside --config "$here/kind.yaml" \
  --image kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed
machine=$(docker inspect -f '{{.NetworkSettings.Networks.kind.IPAddress}}' outside-control-plane)
domain=share.example.test

step "the catalog of this commit, read from disk"
python3 "$release/prepare_catalog.py" --source "$release/catalog-source" --release installer-v0.0.0-test \
  --output "$work/catalog" --task-image "ghcr.io/pillars-infra/pillars-task@sha256:$(printf 'a%.0s' {1..64})"
mkdir "$work/bundles"
for bundle in "$work"/catalog/*.bundle.json; do
  cp "$bundle" "$work/bundles/$(sha256sum "$bundle" | cut -d' ' -f1).bundle.json"
done
export PILLARS_PROFILE_LOCK=$work/catalog/lock.json PILLARS_BUNDLE_CACHE_DIR=$work/bundles
PILLARS_PROFILE_LOCK_SHA256=$(sha256sum "$PILLARS_PROFILE_LOCK" | cut -d' ' -f1)
export PILLARS_PROFILE_LOCK_SHA256
configure() { # PROFILE NAMESPACE SETTINGS
  jq -n --arg profile "$1" --arg namespace "$2" --argjson settings "$3" --arg host "$machine" '{
    profile: $profile, namespace: $namespace, settings: $settings,
    inputs: {"network.podCIDR": "10.244.0.0/16", "network.serviceCIDR": "10.96.0.0/16",
             "network.apiServerHost": $host, "network.apiServerPort": "6443", "network.kubeProxyReplacement": "false"}}' >"$work/$1.json"
}
run() { # COMMAND PROFILE [OPTIONS]
  mkdir -p -m 700 "$work/state"
  "$installer" "$1" --kubeconfig "$KUBECONFIG" --config "$work/$2.json" --state-dir "$work/state" "${@:3}"
}

step "the network, then cert-manager, which needs a network"
configure foundation pillars-system '{}'
run install foundation --approve --timeout 600 >"$work/foundation.log"
curl -fsSL -o "$work/cert-manager.yaml" https://github.com/cert-manager/cert-manager/releases/download/v1.19.0/cert-manager.yaml
echo "e55efbeb20cc0f5557fb64c090d204b9d13ee10c6b01043364f4194bedec6750  $work/cert-manager.yaml" | sha256sum --check
kubectl apply -f "$work/cert-manager.yaml" >/dev/null
kubectl -n cert-manager wait --for=condition=Available deployment --all --timeout=240s
issuer() { kubectl apply -f - <<'YAML'
apiVersion: cert-manager.io/v1
kind: ClusterIssuer
metadata: {name: self-signed}
spec: {selfSigned: {}}
---
apiVersion: cert-manager.io/v1
kind: Certificate
metadata: {name: test-ca, namespace: cert-manager}
spec: {isCA: true, commonName: test CA, secretName: test-ca, issuerRef: {kind: ClusterIssuer, name: self-signed}}
---
apiVersion: cert-manager.io/v1
kind: ClusterIssuer
metadata: {name: test}
spec: {ca: {secretName: test-ca}}
YAML
}
retry issuer
kubectl wait --for=condition=Ready clusterissuer/test --timeout=60s

step "install, and install again without a change"
configure outside-computers outside "$(jq -n --arg machine outside-control-plane --arg address "$machine" --arg domain "$domain" '{
  "outside.trustDomain": "network.example.test", "outside.machine": $machine, "outside.address": $address,
  "outside.pagesDomain": $domain, "outside.clusterIssuer": "test"}')"
for _ in 1 2; do
  run install outside-computers --approve --timeout 600 --receipt "$work/receipt.json" >"$work/install.log"
  jq -e '.receipt.verification == "workloads_ready" and .receipt.consumerTrafficVerified == false' "$work/receipt.json"
done

step "a computer joins and shares a page"
manifest=$(jq -r '.componentSources[] | select(.release | startswith("node-v")) | .manifestURL' "$release/catalog-source/source-lock.json")
curl -fsSL -o "$work/among-node" "${manifest%/*}/among-node-linux-amd64"
expected=$(jq -r '.files["among-node-linux-amd64"]' "$release/catalog-source/manifests/among-clusters-$(basename "${manifest%/*}").json")
echo "${expected#sha256:}  $work/among-node" | sha256sum --check
chmod +x "$work/among-node"
export AMONG_NODE_HOME=$work/node
relay() { kubectl -n outside exec deploy/outside-computers-relay -c relay -- /node-relay "$@"; }
mkdir "$work/site"; echo "hello from my own computer" >"$work/site/index.html"
python3 -m http.server 3000 --bind 127.0.0.1 --directory "$work/site" >"$work/site.log" 2>&1 & children+=($!)
"$work/among-node" join "$(relay invite --node my-computer --for 1h | jq -r .code)"
"$work/among-node" share web 3000
"$work/among-node" up >"$work/node.log" 2>&1 & children+=($!)
shared() { relay nodes | jq -e '.[0].shares | length == 1' >/dev/null; }
retry shared

step "a visitor sees it only after approval, and only until it is withdrawn"
kubectl -n cert-manager get secret test-ca -o jsonpath='{.data.tls\.crt}' | base64 -d >"$work/ca.pem"
visit() { # HOST PATH [OPTIONS]
  curl -sS --noproxy '*' --max-time 10 --cacert "$work/ca.pem" --resolve "$1:8449:$machine" \
    -b "$work/cookies" -c "$work/cookies" -o "$work/body" -w '%{http_code}' "https://$1:8449$2" "${@:3}"
}
test "$(visit "web-abcdef.$domain" /)" = 401
relay approve --node my-computer --share web --target 127.0.0.1:3000 --access people >/dev/null
link=$(relay invite-visitor --node my-computer --share web --name Visitor | jq -r '.link // .url')
host=$(echo "$link" | cut -d/ -f3 | cut -d: -f1)
test "$(visit "$host" /)" = 401
test "$(visit "$host" /.pillars/open -H 'Content-Type: application/json' -H "Origin: https://$host:8449" \
  --data-binary @<(jq -n --arg secret "${link#*#}" '{secret: $secret}'))" = 200
# The computer reports a moment later that its program runs; the page then opens by itself.
opens() { test "$(visit "$host" /)" = 200; }
retry opens
grep -q "hello from my own computer" "$work/body"
relay withdraw --node my-computer --share web >/dev/null
test "$(visit "$host" /)" != 200
echo "opened after approval, closed after withdrawal"

step "uninstall stops the relay and keeps its register"
run uninstall-plan outside-computers --receipt "$work/uninstall.json" >/dev/null
run uninstall-execute outside-computers --plan-file "$work/uninstall.json" \
  --expect-digest "$(jq -r .digest "$work/uninstall.json")" --approve >"$work/uninstall.log"
test -z "$(kubectl -n outside get deployment -o name)"
kubectl -n outside get persistentvolumeclaim outside-computers-relay
