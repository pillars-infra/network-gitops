#!/bin/sh
# Run inside the existing personal-access-atlantic container. No credential output.
set -eu
umask 077
probe_dir=$(mktemp -d /tmp/atlantic-egress-probe.XXXXXX)
probe_pid=
trap '[ -z "$probe_pid" ] || kill "$probe_pid" 2>/dev/null || true; rm -f "$probe_dir/config.yaml" "$probe_dir/log" "$probe_dir/body"; rmdir "$probe_dir" 2>/dev/null || true' EXIT INT TERM
probe_password=$(awk '/users:/{found=1;next} found && NF>=2 {print $2;exit}' /etc/mihomo/config.yaml)
case "$probe_password" in ''|*[!a-zA-Z0-9_-]*) exit 2;; esac
case "${1:-authorized}" in
  authorized) ;;
  rejected) probe_password="invalid-$probe_password" ;;
  *) exit 2 ;;
esac
printf 'mixed-port: 14891\nallow-lan: false\nmode: rule\nlog-level: silent\nproxies:\n- name: ATLANTIC\n  type: anytls\n  server: direct-la.access.re8ch.com\n  port: 443\n  password: %s\n  sni: direct-la.access.re8ch.com\n  skip-cert-verify: false\nrules: ["MATCH,ATLANTIC"]\n' "$probe_password" > "$probe_dir/config.yaml"
unset probe_password
/mihomo -d "$probe_dir" -f "$probe_dir/config.yaml" > "$probe_dir/log" 2>&1 &
probe_pid=$!
sleep 2
if http_proxy=http://127.0.0.1:14891 wget -q -T 12 -O "$probe_dir/body" http://example.com; then
  [ "${1:-authorized}" = authorized ] || exit 1
  [ -s "$probe_dir/body" ]
  printf 'authorized public AnyTLS request passed\n'
else
  [ "${1:-authorized}" = rejected ] || exit 1
  printf 'invalid AnyTLS credential rejected\n'
fi
