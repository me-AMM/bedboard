#!/usr/bin/env bash
# Stage 2 measurements, run on the VM from the project folder: bash deploy/docker/measure.sh
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1
URL=http://${HOST_IP:-192.168.167.128}:8081   # compose publishes 8081 on the host-only IP only
wait_healthy() { local t0; t0=$(date +%s.%N); until curl -fsS -o /dev/null "$URL/health" 2>/dev/null; do sleep 0.1; done; echo "$(date +%s.%N) - $t0" | bc; }
patch_bed() { curl -fsS -X PATCH -H 'Content-Type: application/json' -d "{\"status\":\"$2\"}" "$URL/api/beds/$1" | python3 -c 'import sys,json; print(json.load(sys.stdin)["status"])'; }
bed_status() { curl -fsS "$URL/api/beds" | python3 -c "import sys,json; print([b['status'] for b in json.load(sys.stdin) if b['id']==$1][0])"; }

echo "== Data survives removing both containers (volume pgdata)"
echo "bed 2 set to: $(patch_bed 2 Cleaning)"
docker compose down >/dev/null 2>&1
T0=$(date +%s.%N); docker compose up -d >/dev/null 2>&1; wait_healthy >/dev/null
printf "warm start (compose up to healthy): %.1f s\n" "$(echo "$(date +%s.%N) - $T0" | bc)"
echo "bed 2 after down/up: $(bed_status 2)"
patch_bed 2 Occupied >/dev/null

echo "== App container restart"
T0=$(date +%s.%N); docker restart app >/dev/null; wait_healthy >/dev/null
printf "app restart to healthy: %.1f s\n" "$(echo "$(date +%s.%N) - $T0" | bc)"

echo "== Disk"
docker image ls --format '{{.Repository}}:{{.Tag}} {{.Size}}' | grep -E 'bedboard-app|postgres'
echo "volume pgdata: $(sudo du -sh "$(docker volume inspect -f '{{.Mountpoint}}' bedboard_pgdata)" | cut -f1)"

echo "== Memory when idle (10 s after last request)"
sleep 10
docker stats --no-stream --format '{{.Name}} {{.MemUsage}} CPU {{.CPUPerc}}' app db

echo "== Behaviour when the app is stopped"
docker stop app >/dev/null
echo "HTTP with app stopped: $(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$URL/health") (000 = no answer)"
docker start app >/dev/null; wait_healthy >/dev/null

echo "== Crash test: stop Gunicorn from inside the container"
docker exec app python -c "import os, signal; os.kill(1, signal.SIGTERM)"
sleep 1
printf "back in %.1f s, RestartCount=%s\n" "$(wait_healthy)" "$(docker inspect -f '{{.RestartCount}}' app)"
