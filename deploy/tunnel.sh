#!/usr/bin/env bash
set -euo pipefail
# Usage: deploy/tunnel.sh hostname UUID /absolute/path/to/UUID.json
host=${1:?}
uuid=${2:?}
credentials=${3:?}
[[ $host =~ ^[a-z0-9.-]+$ && $uuid =~ ^[0-9a-f-]{36}$ && -r $credentials ]]
umask 077
dir="$HOME/.config/shermos"
bin="$HOME/.local/bin/cloudflared"
mkdir -p "$dir" "$HOME/.config/systemd/user"
curl -fsS http://127.0.0.1:18190/health
cat > "$dir/next.yml" <<CONFIG
tunnel: $uuid
credentials-file: $credentials
ingress:
  - hostname: $host
    path: ^/(api/.*|assets/.*|o/.*|health|favicon\.ico)?$
    service: http://127.0.0.1:18190
  - service: http_status:404
CONFIG
"$bin" tunnel --config "$dir/next.yml" ingress validate
mv "$dir/next.yml" "$dir/tunnel.yml"
cat > "$HOME/.config/systemd/user/shermos-tunnel.service" <<SERVICE
[Unit]
Description=Shermos Cloudflare Tunnel
StartLimitIntervalSec=0
[Service]
ExecStart=$bin --no-autoupdate tunnel --config $dir/tunnel.yml run
Restart=always
RestartSec=5
[Install]
WantedBy=default.target
SERVICE
systemctl --user daemon-reload
systemctl --user enable shermos-tunnel
systemctl --user restart shermos-tunnel
