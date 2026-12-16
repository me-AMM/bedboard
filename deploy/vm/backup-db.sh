#!/usr/bin/env bash
# Dump the Bed Board database on the VM (used by Stages 1 and 4) and keep the newest dumps.
# Installed as /usr/local/sbin/bedboard-backup by backup-setup.sh and run as the postgres
# user by bedboard-backup.timer every night.
set -euo pipefail
DB=${DB_NAME:-bedboard}
DIR=${BACKUP_DIR:-/var/backups/bedboard}
KEEP=${KEEP:-7}

F="$DIR/$DB-$(date +%Y%m%d-%H%M%S).dump"
pg_dump --format=custom --dbname="$DB" --file="$F.part"
mv "$F.part" "$F"
# keep the newest $KEEP dumps
ls -1t "$DIR/$DB"-*.dump | tail -n +$((KEEP + 1)) | xargs -r rm -f --
echo "backup written: $F ($(du -h "$F" | cut -f1))"
