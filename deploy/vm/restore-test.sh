#!/usr/bin/env bash
# Prove the newest backup can be restored: load it into a scratch database, time it,
# compare row counts with the live database, then drop the scratch copy.
# The live database is not touched.   bash deploy/vm/restore-test.sh
set -euo pipefail
cd /tmp   # the postgres user cannot enter the project folder
DB=${DB_NAME:-bedboard}
DIR=${BACKUP_DIR:-/var/backups/bedboard}
TEST_DB=${DB}_restore_test
pg() { sudo -u postgres "$@"; }
counts() {
    pg psql -d "$1" -tAc "SELECT (SELECT count(*) FROM wards) || ' wards, '
        || (SELECT count(*) FROM beds) || ' beds, '
        || (SELECT count(*) FROM bed_events) || ' status changes'"
}

DUMP=$(pg sh -c "ls -1t '$DIR'/'$DB'-*.dump 2>/dev/null" | head -n 1 || true)
[ -n "$DUMP" ] || { echo "No backup found in $DIR. Run: bash deploy/vm/backup-setup.sh"; exit 1; }

pg dropdb --if-exists "$TEST_DB" 2>/dev/null   # leftover from an interrupted run
T0=$(date +%s.%N)
pg createdb "$TEST_DB"
pg pg_restore --no-owner --exit-on-error --dbname="$TEST_DB" "$DUMP"
T1=$(date +%s.%N)

echo "restored $DUMP in $(printf '%.2f' "$(echo "$T1 - $T0" | bc)") s"
echo "live database:     $(counts "$DB")"
echo "restored database: $(counts "$TEST_DB")   (differs only if beds changed after the backup)"
pg dropdb "$TEST_DB"
