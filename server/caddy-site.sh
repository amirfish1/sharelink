#!/bin/sh
# Render before touching either file. Caddy resolves imports and global defaults.
set -eu
config=$1 domain=$2 tls=$3 paths=$4 listen=$5 port=$6
binding=$(python3 - "$config" <<'PYTHON'
import ipaddress
import json
import os
import subprocess
import sys

if not os.path.getsize(sys.argv[1]):
    sys.exit(0)
config = json.loads(subprocess.check_output(
    ["caddy", "adapt", "--config", sys.argv[1], "--adapter", "caddyfile"]))
http = config.get("apps", {}).get("http", {})
ports = {str(http.get("https_port", 443)), str(http.get("http_port", 80))}
addresses = set()
for server in http.get("servers", {}).values():
    for listener in server.get("listen", []):
        host, _, port = listener.rpartition(":")
        if port in ports:
            addresses.add(host)

if len(addresses) > 1:
    sys.exit("Multiple Caddy web addresses. Use --proxy none and configure the site manually.")
host = next(iter(addresses), "")
if host:
    print("bind", ipaddress.ip_address(host.strip("[]")))
PYTHON
)
cat <<END
$domain {
	$binding
	log {
		output discard
	}
	$tls
	request_body {
		max_size 8KB
	}
	header {
		Strict-Transport-Security "max-age=31536000"
		-Server
	}
	@share path_regexp $paths
	handle @share {
		reverse_proxy $listen:$port {
			header_up -Cookie
			header_up -Authorization
		}
	}
	handle {
		respond 404
	}
}
END
