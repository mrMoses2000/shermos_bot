#!/bin/bash
# Probe the public edge only after origin health succeeds. Never recreate DNS.
set -eu
host=$(awk '$2=="hostname:" {print $3;exit}' "$HOME/.config/shermos/tunnel.yml")
probe() { curl -fsS --max-time 10 "$1" | grep -q 'shermos-mini-api'; }
for attempt in 1 2 3; do
    probe http://127.0.0.1:18190/health || { echo "Origin unavailable"; exit 1; }
    probe "https://$host/health" && exit 0
    sleep 8
done
# Validate the configuration before restarting the connector.
if ! "$HOME/.local/bin/cloudflared" tunnel --config "$HOME/.config/shermos/tunnel.yml" ingress validate; then
    exit 1
fi
echo "Public check failed three times, restarting connector"
systemctl --user restart shermos-tunnel
sleep 12
probe "https://$host/health"
