#!/bin/sh
# Download a specific immutable candidate. Never execute floating branch content.
set -eu
fail() { printf '%s\n' "$*" >&2; exit 1; }
version='' manifest_sha='' destination=''
while [ "$#" -gt 0 ]; do
 case "$1" in
  --version|--manifest-sha256|--destination)
   [ "$#" -ge 2 ] || fail 'missing bootstrap option value'
   case "$1" in --version) version=$2;; --manifest-sha256) manifest_sha=$2;; --destination) destination=$2;; esac; shift 2;;
  --) shift; break;;
  *) fail 'usage: bootstrap.sh --version installer-vVERSION --manifest-sha256 TRUSTED_SHA256 --destination NEW_DIR -- install --kubeconfig FILE --config FILE --state-dir PRIVATE_DIR --approve';;
 esac
done
case "$version" in installer-v*) ;; *) fail 'an explicit installer-v candidate version is required';; esac
case "$version" in *[!a-zA-Z0-9._-]*) fail 'invalid release version';; esac
[ ${#manifest_sha} -eq 64 ] || fail 'trusted manifest SHA256 must have 64 hex characters'
case "$manifest_sha" in *[!a-f0-9]*) fail 'invalid trusted manifest SHA256';; esac
[ -n "$destination" ] || fail 'a new private --destination is required'
[ "$(uname -s)" = Linux ] || fail 'this candidate bootstrap supports Linux only'
case "$(uname -m)" in x86_64) arch=amd64;; aarch64|arm64) arch=arm64;; *) fail 'unsupported architecture';; esac
[ "$#" -gt 0 ] && [ "$1" = install ] || fail 'explicit install command required'
have_kube=false have_config=false have_state=false approved=false
for arg in "$@"; do
 case "$arg" in --kubeconfig) have_kube=true;; --config) have_config=true;; --state-dir) have_state=true;; --approve) approved=true;; esac
done
[ "$have_kube" = true ] && [ "$have_config" = true ] && [ "$have_state" = true ] && [ "$approved" = true ] || fail 'install requires explicit --kubeconfig, --config, --state-dir and --approve'
command -v curl >/dev/null || fail 'curl is required for download'
command -v sha256sum >/dev/null || fail 'sha256sum is required for verification'
umask 077
mkdir -m 700 "$destination" || fail 'destination must be new; refusing overwrite'
destination=$(cd "$destination" && pwd -P)
base="https://github.com/pillars-infra/network-gitops/releases/download/$version"
curl --proto '=https' --tlsv1.2 --fail --location --silent --show-error "$base/SHA256SUMS" -o "$destination/SHA256SUMS"
printf '%s  %s\n' "$manifest_sha" "$destination/SHA256SUMS" | sha256sum -c >/dev/null || fail 'manifest SHA256 mismatch'
verify() {
 name=$1
 expected=$(awk -v n="$name" '$2==n {print $1}' "$destination/SHA256SUMS")
 [ ${#expected} -eq 64 ] || fail 'asset missing or duplicated in trusted manifest'
 case "$expected" in *[!a-f0-9]*) fail 'invalid asset digest';; esac
 curl --proto '=https' --tlsv1.2 --fail --location --silent --show-error "$base/$name" -o "$destination/$name"
 printf '%s  %s\n' "$expected" "$destination/$name" | sha256sum -c >/dev/null || fail 'asset SHA256 mismatch'
}
verify "pillars-installer-linux-$arch.tar.gz"
verify profiles.tar.gz
# Both archives are generated from checked paths by the candidate workflow.
# Check before extraction; never extract absolute paths or parent traversals.
for a in "pillars-installer-linux-$arch.tar.gz" profiles.tar.gz; do
 tar -tzf "$destination/$a" | while IFS= read -r entry; do
  case "$entry" in /*|../*|*/../*|*/..) fail 'unsafe release archive member';; esac
 done
 tar -xzf "$destination/$a" -C "$destination"
done
chmod 600 "$destination/SHA256SUMS"
export PILLARS_PROFILE_LOCK="$destination/profiles/lock.json"
lock_sha=$(awk '$2=="profiles/lock.json" {print $1}' "$destination/SHA256SUMS")
[ ${#lock_sha} -eq 64 ] || fail 'catalog digest absent'
export PILLARS_PROFILE_LOCK_SHA256="$lock_sha"
exec "$destination/pillars-installer" "$@"
