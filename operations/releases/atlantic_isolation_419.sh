#!/bin/sh
# Incident-authorized node isolation; run on each Atlantic node after baseline gates.
set -eu
table=re8ch_autonomy_419
unit=re8ch-autonomy-419-rollback
case "${1:-}" in
  restore)
    nft list table inet "$table" >/dev/null 2>&1 && nft delete table inet "$table"
    exit 0
    ;;
  isolate) shift ;;
  *) echo 'usage: atlantic_isolation_419.sh isolate tcp/IPV4/PORT udp/IPV4/PORT... | restore' >&2; exit 2 ;;
esac
[ "$(id -u)" = 0 ]
[ "$#" -gt 0 ]
command -v nft >/dev/null
command -v systemd-run >/dev/null
nft list table inet "$table" >/dev/null 2>&1 && { echo 'exercise already active' >&2; exit 1; }
addresses=
for tuple in "$@"; do
  protocol=${tuple%%/*}; remaining=${tuple#*/}; address=${remaining%%/*}; port=${remaining#*/}
  case "$protocol" in tcp|udp) ;; *) exit 2 ;; esac
  case "$port" in ''|*[!0-9]*) exit 2 ;; esac
  [ "$port" -gt 0 ] && [ "$port" -le 65535 ]
  printf '%s\n' "$address" | awk -F. 'NF != 4 {exit 1} {for(i=1;i<=4;i++) if($i !~ /^[0-9]+$/ || $i>255) exit 1}' || exit 2
  case "$address" in
    *[!0-9.]*|''|0.*|127.*|169.254.*) echo 'only explicit reviewed remote IPv4 addresses allowed' >&2; exit 2 ;;
  esac
  # Never block Atlantic control plane, worker, loopback or DNS destinations.
  case "$address" in 2.29.219.31|2.28.106.230|10.250.0.105) echo 'protected Atlantic address' >&2; exit 2 ;; esac
  addresses="${addresses}${addresses:+, }${address} . ${protocol} . ${port}"
done
# The independent local timer is armed before packets are rejected.
systemd-run --quiet --unit="$unit" --on-active=300s /bin/sh -c "nft delete table inet $table 2>/dev/null || true"
trap 'nft delete table inet "$table" 2>/dev/null || true' HUP INT TERM
nft -f - <<EOF
table inet $table {
  set remote_ports { type ipv4_addr . inet_proto . inet_service; elements = { $addresses }; }
  chain out { type filter hook output priority -20; policy accept; ip daddr . meta l4proto . th dport @remote_ports counter reject; }
  chain forward { type filter hook forward priority -20; policy accept; ip daddr . meta l4proto . th dport @remote_ports counter reject; ip saddr . meta l4proto . th sport @remote_ports counter reject; }
  chain in { type filter hook input priority -20; policy accept; ip saddr . meta l4proto . th sport @remote_ports counter reject; }
}
EOF
echo 'Exact destination/port isolation active; local automatic rollback armed for 300 seconds'
nft list table inet "$table"
