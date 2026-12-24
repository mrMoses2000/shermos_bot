#!/bin/bash
# The second model of the bot. Needs Codex on this computer, signed in: codex login
set -eu
here=$(cd "$(dirname "$0")" && pwd)
units="$HOME/.config/systemd/user"
mkdir -p "$units"
"$here/codex-key"
cat > "$units/shermos-codex-key.service" <<SERVICE
[Unit]
Description=Sign-in of Codex for the Shermos bot, without the key that renews it
[Service]
Type=oneshot
ExecStart=$here/codex-key
TimeoutStartSec=120
SERVICE
cat > "$units/shermos-codex-key.path" <<PATH_UNIT
[Unit]
Description=Pass a renewed sign-in of Codex on to the Shermos bot
[Path]
PathChanged=$HOME/.codex/auth.json
[Install]
WantedBy=default.target
PATH_UNIT
cat > "$units/shermos-codex-key.timer" <<TIMER
[Unit]
Description=Look whether the sign-in of Codex is about to end
[Timer]
OnBootSec=2min
OnUnitActiveSec=12h
[Install]
WantedBy=timers.target
TIMER
systemctl --user daemon-reload
systemctl --user enable --now shermos-codex-key.path shermos-codex-key.timer
