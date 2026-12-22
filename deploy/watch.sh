#!/bin/bash
set -eu
here=$(cd "$(dirname "$0")" && pwd)
units="$HOME/.config/systemd/user"
mkdir -p "$units"
cat > "$units/shermos-check.service" <<SERVICE
[Unit]
Description=Check Shermos public route and local origin
[Service]
Type=oneshot
ExecStart=$here/check-tunnel.sh
TimeoutStartSec=120
SERVICE
cat > "$units/shermos-check.timer" <<TIMER
[Unit]
Description=Monitor Shermos tunnel
[Timer]
OnBootSec=3min
OnUnitInactiveSec=5min
[Install]
WantedBy=timers.target
TIMER
systemctl --user daemon-reload
systemctl --user enable --now shermos-check.timer
systemctl --user start shermos-check.service
cat > "$units/shermos-backup.service" <<SERVICE
[Unit]
Description=Shermos nightly database and gallery snapshot
[Service]
Type=oneshot
ExecStart=$here/backup.sh
SERVICE
cat > "$units/shermos-backup.timer" <<TIMER
[Unit]
Description=Daily Shermos backup
[Timer]
OnCalendar=*-*-* 03:25:00
Persistent=true
[Install]
WantedBy=timers.target
TIMER
systemctl --user daemon-reload
systemctl --user enable --now shermos-backup.timer
