#!/usr/bin/env bash
# Stage 4: switch the cluster to the hybrid design and test it. Run on the VM: bash deploy/k8s/hybrid.sh
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1
NS="-n bedboard"
URL="http://$(minikube ip):30080"
now() { date +%s.%N; }
since() { printf "%.1f" "$(echo "$(now) - $1" | bc)"; }
ready() { kubectl $NS get deploy bedboard -o jsonpath='{.status.readyReplicas}'; }
bed() { curl -fsS "$1/api/beds" | python3 -c "import sys,json; print([b['status'] for b in json.load(sys.stdin) if b['id']==$2][0])"; }

echo "== 1. Open PostgreSQL on the VM to the cluster network only"
bash deploy/vm/hybrid-db.sh

echo "== 2. Retire the in-cluster database, point the app at the VM"
# Delete only the database Deployment and Service. The PVC stays, so the Stage 3 data
# is still there when you switch back (kubectl apply -f k8s/10-postgres.yaml -f k8s/20-app.yaml).
kubectl $NS delete deployment/db service/db --ignore-not-found >/dev/null
T0=$(now)
kubectl apply -f k8s/hybrid/app-hybrid.yaml >/dev/null
kubectl $NS rollout status deploy/bedboard --timeout=180s >/dev/null
echo "hybrid rollout ready in $(since $T0) s"
kubectl $NS get pods -o wide --no-headers | awk '{print "  ", $1, $3, $6}'
echo "app Pod sees DB_HOST=$(kubectl $NS exec deploy/bedboard -- printenv DB_HOST </dev/null)"

echo "== 3. Same data: change a bed through Kubernetes, read it through the Stage 1 VM app"
curl -fsS -X PATCH -H 'Content-Type: application/json' -d '{"status":"Cleaning"}' "$URL/api/beds/4" >/dev/null
echo "bed 4 via Kubernetes: $(bed "$URL" 4), via VM Nginx (Stage 1): $(bed http://127.0.0.1 4)"

echo "== 4. Data survives deleting all app Pods"
T0=$(now); kubectl $NS delete pod -l app=bedboard --wait=false >/dev/null
sleep 1; until [ "$(ready)" = "2" ]; do sleep 0.2; done
echo "2 new Pods ready in $(since $T0) s; bed 4 still: $(bed "$URL" 4)"
curl -fsS -X PATCH -H 'Content-Type: application/json' -d '{"status":"Occupied"}' "$URL/api/beds/4" >/dev/null

echo "== 5. Scaling 2 -> 4 and back"
T0=$(now); kubectl $NS scale deploy/bedboard --replicas=4 >/dev/null
until [ "$(ready)" = "4" ]; do sleep 0.2; done
echo "4 ready in $(since $T0) s"
kubectl $NS scale deploy/bedboard --replicas=2 >/dev/null

echo "== 6. Database down (stop PostgreSQL on the VM)"
sudo systemctl stop postgresql
sleep 8
echo "health with DB stopped: $(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$URL/health"); Pods restarted by liveness: $(kubectl $NS get pods -l app=bedboard -o jsonpath='{.items[*].status.containerStatuses[0].restartCount}')"
T0=$(now); sudo systemctl start postgresql
until curl -fsS -o /dev/null "$URL/health" 2>/dev/null; do sleep 0.2; done
echo "service back $(since $T0) s after PostgreSQL started"

echo "== 6b. Database unreachable (ufw drops the cluster's packets for 40 s)"
# A stopped database refuses connections at once; an unreachable one makes them hang.
# Liveness uses /livez, which never touches the database, so the Pods must not restart.
RULE=(from 192.168.49.0/24 to any port 5432 proto tcp)
trap 'sudo ufw allow "${RULE[@]}" >/dev/null' EXIT   # always put the rule back
sudo ufw delete allow "${RULE[@]}" >/dev/null
sleep 40
echo "after 40 s: ready=$(kubectl $NS get pods -l app=bedboard -o jsonpath='{.items[*].status.containerStatuses[0].ready}'), restarts=$(kubectl $NS get pods -l app=bedboard -o jsonpath='{.items[*].status.containerStatuses[0].restartCount}')"
T0=$(now); sudo ufw allow "${RULE[@]}" >/dev/null
until curl -fsS -o /dev/null "$URL/health" 2>/dev/null; do sleep 0.2; done
echo "service back $(since $T0) s after the database was reachable again"

echo "== 7. Memory when idle"
sleep 10
minikube ssh -- sudo crictl stats --label io.kubernetes.container.name=app 2>/dev/null </dev/null | tail -n +2 | awk '{print "app Pod:", $4}'
# cgroup of the PostgreSQL service, like deploy/vm/measure.sh (ps would also count the
# PostgreSQL processes of the Stage 2 container on this VM)
PGSVC="postgresql@$(ls /etc/postgresql | sort -V | tail -1)-main.service"
CG=/sys/fs/cgroup$(systemctl show -p ControlGroup --value "$PGSVC")
echo "PostgreSQL on VM: $(( ($(cat "$CG/memory.current") - $(awk '$1=="inactive_file" {print $2}' "$CG/memory.stat")) / 1048576 )) MB"
echo "minikube node: $(docker stats --no-stream --format '{{.MemUsage}}' minikube)"
