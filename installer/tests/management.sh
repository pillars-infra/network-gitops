#!/usr/bin/env bash
# Installs all three products together on an empty cluster, from their own releases.
# Use: management.sh INSTALLER_BINARY   (needs kind, kubectl, docker, jq)
set -euo pipefail
installer=$(realpath "$1")
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
finish() {
  status=$?
  if [ $status -ne 0 ]; then
    tail -n 20 "$work"/*.log || true
    kubectl get pods,jobs -A -o wide || true
    kubectl get events -A --field-selector type=Warning --sort-by=.lastTimestamp | tail -n 30 || true
    for pod in $(kubectl -n pillars-system get pods -o name); do
      echo "-- $pod"; kubectl -n pillars-system logs "$pod" --all-containers --tail=15 || true
    done
  fi
  kind delete cluster --name management >/dev/null 2>&1 || true
  rm -rf "$work"
  exit $status
}
trap finish EXIT

export KUBECONFIG=$work/kubeconfig
kind create cluster --name management --config "$here/kind.yaml" \
  --image kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed
machine=$(docker inspect -f '{{.NetworkSettings.Networks.kind.IPAddress}}' management-control-plane)

# A change is tested before its own task image exists, so the last published one runs the tasks.
task=ghcr.io/pillars-infra/pillars-task@sha256:85372c0544eb5e61988515b767a5936d955c472a9e24d58bcf6217c9fd3d832e
python3 "$here/../release/products.py" resolve "$work/catalog" --release installer-v0.0.0-test --task-image "$task"
export PILLARS_PROFILE_LOCK=$work/catalog/profiles/lock.json
PILLARS_PROFILE_LOCK_SHA256=$(sha256sum "$PILLARS_PROFILE_LOCK" | cut -d' ' -f1)
export PILLARS_PROFILE_LOCK_SHA256
jq -n --arg host "$machine" '{profile: "management", namespace: "pillars-system", settings: {},
  inputs: {"network.podCIDR": "10.244.0.0/16", "network.serviceCIDR": "10.96.0.0/16",
           "network.apiServerHost": $host, "network.apiServerPort": "6443", "network.kubeProxyReplacement": "false"}}' >"$work/config.json"
mkdir -m 700 "$work/state"
for _ in 1 2; do
  "$installer" install --kubeconfig "$KUBECONFIG" --config "$work/config.json" --state-dir "$work/state" \
    --approve --timeout 900 --receipt "$work/receipt.json" >"$work/install.log"
  jq -c .receipt.verification "$work/receipt.json"
done
kubectl -n pillars-system get deployments,daemonsets
