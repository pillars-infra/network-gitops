#!/bin/sh
# Download one explicit independent native program, never floating branch code.
set -eu
fail() { printf '%s\n' "$*" >&2; exit 1; }
version='' manifest_sha='' destination='' program=installer
while [ "$#" -gt 0 ]; do
 case "$1" in
  --version|--manifest-sha256|--destination|--program)
   [ "$#" -ge 2 ] || fail 'missing bootstrap option value'
   case "$1" in --version) version=$2;; --manifest-sha256) manifest_sha=$2;; --destination) destination=$2;; --program) program=$2;; esac; shift 2;;
  --) shift; break;;
  *) fail 'usage: bootstrap.sh --version installer-vVERSION --manifest-sha256 TRUSTED_SHA256 --destination NEW_DIR [--program installer|adoption|tools] -- COMMAND --kubeconfig FILE --config FILE --state-dir PRIVATE_DIR';;
 esac
done
case "$version" in installer-v*) ;; *) fail 'an explicit installer-v candidate version is required';; esac
case "$version" in *[!a-zA-Z0-9._-]*) fail 'invalid release version';; esac
case "$program" in installer|adoption|tools) ;; *) fail 'unknown native program';; esac
[ ${#manifest_sha} -eq 64 ] || fail 'trusted manifest SHA256 must have 64 hex characters'
case "$manifest_sha" in *[!a-f0-9]*) fail 'invalid trusted manifest SHA256';; esac
[ -n "$destination" ] || fail 'a new private --destination is required'
[ "$(uname -s)" = Linux ] || fail 'this candidate bootstrap supports Linux only'
case "$(uname -m)" in x86_64) arch=amd64;; aarch64|arm64) arch=arm64;; *) fail 'unsupported architecture';; esac
[ "$#" -gt 0 ] || fail 'explicit native command required'
operation=$1
case "$program:$operation" in installer:install|adoption:plan|adoption:reconcile|tools:install) ;; *) fail 'installer requires install; adoption requires explicit plan or reconcile';; esac
have_kube=false have_config=false have_state=false have_receipt=false approved=false digest='' previous=''
for arg in "$@"; do
 if [ -n "$previous" ]; then
  [ -n "$arg" ] || fail 'empty native option value'
  case "$arg" in --*) fail 'missing native option value';; esac
  case "$previous" in --kubeconfig) have_kube=true;; --config) have_config=true;; --state-dir) have_state=true;; --receipt) have_receipt=true;; --expect-digest) digest=$arg;; esac
  previous=''
 else
  case "$arg" in --kubeconfig|--config|--state-dir|--receipt|--expect-digest) previous=$arg;; --approve) approved=true;; esac
 fi
done
[ -z "$previous" ] || fail 'missing native option value'
if [ "$program" != tools ]; then
 [ "$have_kube" = true ] && [ "$have_config" = true ] && [ "$have_state" = true ] || fail 'explicit --kubeconfig, --config and --state-dir are required'
fi
if [ "$program" = adoption ]; then
 [ "$have_receipt" = true ] || fail 'adoption requires explicit --receipt'
 if [ "$operation" = plan ]; then
  [ "$approved" = false ] && [ -z "$digest" ] || fail 'plan does not accept execution approval'
 else
  [ "$approved" = true ] && [ ${#digest} -eq 64 ] || fail 'reconcile requires --approve and reviewed --expect-digest'
  case "$digest" in *[!a-f0-9]*) fail 'invalid reviewed plan digest';; esac
 fi
elif [ "$program" = installer ]; then
 [ "$approved" = true ] || fail 'install requires explicit --approve'
else
 [ "$#" -eq 1 ] || fail 'tools install accepts no cluster arguments'
fi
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
extract() {
 tar -tzf "$destination/$1" | while IFS= read -r entry; do
  case "$entry" in /*|../*|*/../*|*/..) fail 'unsafe release archive member';; esac
 done
 tar -tvzf "$destination/$1" | awk 'substr($1,1,1)!="-" && substr($1,1,1)!="d" {exit 1}' || fail 'links or special archive members forbidden'
 tar -xzf "$destination/$1" -C "$destination"
}
if [ "$program" = tools ]; then
 verify cli-install.sh
 exec sh "$destination/cli-install.sh" --destination "$destination/bin"
fi
verify "pillars-$program-linux-$arch.tar.gz"
extract "pillars-$program-linux-$arch.tar.gz"
[ -f "$destination/pillars-$program" ] && [ ! -L "$destination/pillars-$program" ] || fail 'native executable absent'
chmod 700 "$destination/pillars-$program"
if [ "$program" = installer ]; then
 verify profiles.tar.gz
 extract profiles.tar.gz
 lock_sha=$(awk '$2=="profiles/lock.json" {print $1}' "$destination/SHA256SUMS")
 [ ${#lock_sha} -eq 64 ] || fail 'catalog digest absent'
 printf '%s  %s\n' "$lock_sha" "$destination/profiles/lock.json" | sha256sum -c >/dev/null || fail 'catalog digest mismatch'
 export PILLARS_PROFILE_LOCK="$destination/profiles/lock.json" PILLARS_PROFILE_LOCK_SHA256="$lock_sha"
 mkdir -m 700 "$destination/bundle-cache"
 for bundle in "$destination"/profiles/*.bundle.json; do
  [ -f "$bundle" ] || continue
  name=${bundle##*/}
  expected=$(awk -v n="$name" '$2==n {print $1}' "$destination/SHA256SUMS")
  [ ${#expected} -eq 64 ] || fail 'component digest absent or duplicated'
  printf '%s  %s\n' "$expected" "$bundle" | sha256sum -c >/dev/null || fail 'component digest mismatch'
  cp "$bundle" "$destination/bundle-cache/$expected.bundle.json"
  chmod 400 "$destination/bundle-cache/$expected.bundle.json"
 done
 chmod 500 "$destination/bundle-cache"
 export PILLARS_BUNDLE_CACHE_DIR="$destination/bundle-cache"
fi
chmod 600 "$destination/SHA256SUMS"
exec "$destination/pillars-$program" "$@"
