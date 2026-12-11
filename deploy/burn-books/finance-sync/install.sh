#!/usr/bin/env bash
# Install the burn-books-finance-sync systemd timer on app-dev1 (every 6 hours at :35, as before).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
cat > /etc/systemd/system/burn-books-finance-sync.service <<EOF
[Unit]
Description=Burn Books -> Cyberellum Finance signed snapshot
After=docker.service
[Service]
Type=oneshot
ExecStart=/usr/bin/env bash $HERE/sync.sh
EOF
cat > /etc/systemd/system/burn-books-finance-sync.timer <<'EOF'
[Unit]
Description=Burn Books -> Cyberellum Finance every 6 hours
[Timer]
OnCalendar=*-*-* 00/6:35:00
Persistent=true
[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now burn-books-finance-sync.timer
systemctl list-timers burn-books-finance-sync.timer --no-pager | head -3
