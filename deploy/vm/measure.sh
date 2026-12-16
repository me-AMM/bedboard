#!/usr/bin/env bash
# Stage 1 measurements for the comparison table (Table 7 of the brief).
set -uo pipefail
cd "$(dirname "$0")/../.."

echo "== API test: set bed 1 to Cleaning, then back to Free"
curl -fsS -X PATCH -H 'Content-Type: application/json' -d '{"status":"Cleaning"}' http://127.0.0.1/api/beds/1; echo
curl -fsS -X PATCH -H 'Content-Type: application/json' -d '{"status":"Free"}' http://127.0.0.1/api/beds/1; echo
sudo -u postgres psql -d bedboard -tAc "SELECT COUNT(*) || ' status changes recorded' FROM bed_events"

echo "== Time to start the service (restart app until /health answers)"
T0=$(date +%s.%N)
sudo systemctl restart bedboard
until curl -fsS -o /dev/null http://127.0.0.1/health; do sleep 0.05; done
T1=$(date +%s.%N)
printf "app start: %.2f s\n" "$(echo "$T1 - $T0" | bc)"
echo "VM boot (systemd-analyze): $(systemd-analyze | head -1)"

echo "== Disk"
echo "app folder incl. venv: $(du -sh . | cut -f1)"
echo "PostgreSQL data: $(sudo du -sh /var/lib/postgresql | cut -f1)"
echo "whole VM root disk used: $(df -h / | awk 'NR==2{print $3}')"

echo "== Memory when idle"
sleep 5
free -m | awk 'NR==2{print "VM RAM used: " $3 " MB of " $2 " MB"}'
for p in gunicorn postgres nginx; do
  ps -C "$p" -o rss= 2>/dev/null | awk -v n="$p" '{s+=$1} END {printf "%s RSS: %.0f MB\n", n, s/1024}'
done

echo "== Behaviour when the app is stopped"
sudo systemctl stop bedboard
echo "HTTP code with app stopped: $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/health)"
sudo systemctl start bedboard
until curl -fsS -o /dev/null http://127.0.0.1/health; do sleep 0.05; done
echo "app back up after manual start"
