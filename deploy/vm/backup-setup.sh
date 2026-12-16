#!/usr/bin/env bash
# Install the nightly database backup on the VM (02:15, newest 7 dumps kept in
# /var/backups/bedboard) and take one backup now. Safe to run again.
#   bash deploy/vm/backup-setup.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

sudo install -m 755 deploy/vm/backup-db.sh /usr/local/sbin/bedboard-backup
sudo install -d -o postgres -g postgres -m 700 /var/backups/bedboard
sudo cp deploy/vm/bedboard-backup.service deploy/vm/bedboard-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now bedboard-backup.timer 2>/dev/null

sudo systemctl start bedboard-backup.service
sudo journalctl -u bedboard-backup.service -o cat --no-pager | grep 'backup written' | tail -n 1
systemctl list-timers bedboard-backup.timer --no-pager | head -n 2
