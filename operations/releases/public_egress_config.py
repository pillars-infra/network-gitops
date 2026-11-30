"""Render credential-bearing Mihomo config to stdout for approved Secret custody."""
import argparse
import getpass
import sys

import yaml


def configs(hostname, password):
    if not hostname or ":" in hostname or "/" in hostname:
        raise ValueError("a public DNS hostname is required")
    if len(password) < 32:
        raise ValueError("egress password must contain at least 32 characters")
    server = {
        "mode": "direct", "rules": ["MATCH,DIRECT"],
        "listeners": [{"name": "public-egress", "type": "trojan", "listen": "0.0.0.0", "port": 8443,
                       "users": [{"username": "re8ch-main", "password": password}],
                       "certificate": "/tls/tls.crt", "private-key": "/tls/tls.key"}],
    }
    provider = {"proxies": [{"name": "ATLANTIC-PUBLIC", "type": "trojan", "server": hostname,
                              "port": 443, "password": password, "sni": hostname,
                              "skip-cert-verify": False, "udp": True}]}
    return server, provider


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--side", choices=["server", "provider"], required=True)
    args = parser.parse_args()
    password = getpass.getpass("Shared egress credential: ")
    server, provider = configs(args.hostname, password)
    yaml.safe_dump(server if args.side == "server" else provider, sys.stdout, sort_keys=False)
