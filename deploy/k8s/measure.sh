#!/usr/bin/env bash
# Stage 3 tests and measurements, run on the VM: bash deploy/k8s/measure.sh
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1
NS="-n bedboard"
URL="http://$(minikube ip):30080"
now() { date +%s.%N; }
since() { printf "%.1f" "$(echo "$(now) - $1" | bc)"; }
patch_bed() { curl -fsS -X PATCH -H 'Content-Type: application/json' -d "{\"status\":\"$2\"}" "$URL/api/beds/$1" >/dev/null; }
bed_status() { curl -fsS "$URL/api/beds" | python3 -c "import sys,json; print([b['status'] for b in json.load(sys.stdin) if b['id']==$1][0])"; }
ready() { kubectl $NS get deploy bedboard -o jsonpath='{.status.readyReplicas}'; }

# Poll the Service in the background and count failed requests during each test
# (about 15 requests a second, each with a 2 s limit)
probe_start() { rm -f /tmp/probe; ( while true; do curl -s -o /dev/null -w '%{http_code}\n' --max-time 2 "$URL/health" >> /tmp/probe; sleep 0.05; done ) & PROBE=$!; }
probe_stop() { kill $PROBE 2>/dev/null; wait $PROBE 2>/dev/null; echo "requests during test: $(wc -l < /tmp/probe), failed: $(grep -vc '^200$' /tmp/probe)"; }

# Stage 3 only: in hybrid mode the steps below would switch the cluster back to Stage 3
DBHOST=$(kubectl $NS get deploy bedboard -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="DB_HOST")].value}' 2>/dev/null)
[ "$DBHOST" = "db" ] || { echo "Cluster is not in Stage 3 mode (DB_HOST=$DBHOST). Switch first: kubectl apply -f k8s/10-postgres.yaml -f k8s/20-app.yaml"; exit 1; }

echo "== Time to deploy (delete both Deployments, apply again; images already in the cluster, PVC kept)"
kubectl $NS delete deployment/bedboard deployment/db --wait=true >/dev/null
kubectl $NS wait --for=delete pod -l 'app in (bedboard,db)' --timeout=120s >/dev/null 2>&1
T0=$(now)
kubectl apply -f k8s/10-postgres.yaml -f k8s/20-app.yaml >/dev/null
until [ "$(ready)" = "2" ] && curl -fsS -o /dev/null --max-time 2 "$URL/health" 2>/dev/null; do sleep 0.2; done
echo "deploy to 2 ready Pods and a healthy service: $(since $T0) s"

echo "== Self-healing: delete one app Pod"
kubectl $NS get pods -l app=bedboard --no-headers | awk '{print "before:", $1}'
probe_start
VICTIM=$(kubectl $NS get pods -l app=bedboard -o name | head -1)
T0=$(now); kubectl $NS delete "$VICTIM" --wait=false >/dev/null
sleep 1
until [ "$(ready)" = "2" ]; do sleep 0.2; done
echo "deleted $VICTIM, back to 2 ready Pods in $(since $T0) s"
probe_stop
kubectl $NS get pods -l app=bedboard --no-headers | awk '{print "after: ", $1, $5}'

echo "== Scaling: 2 -> 4 replicas with one command, then back to 2"
probe_start
T0=$(now); kubectl $NS scale deploy/bedboard --replicas=4 >/dev/null
until [ "$(ready)" = "4" ]; do sleep 0.2; done
echo "4 ready Pods in $(since $T0) s"
kubectl $NS get pods -l app=bedboard --no-headers | awk '{print "  ", $1, $2}'
echo "Pods answering (served by):"
for _ in $(seq 1 12); do curl -fsS "$URL/" | grep -o 'served by [^<]*'; done | sort | uniq -c
kubectl $NS scale deploy/bedboard --replicas=2 >/dev/null
sleep 10   # the two removed Pods finish their 5 s preStop pause and shut down
printf "scale 2 -> 4 -> 2, "; probe_stop

echo "== Data survives deleting the database Pod (PVC)"
patch_bed 3 Cleaning; echo "bed 3 set to: $(bed_status 3)"
T0=$(now); kubectl $NS delete pod -l app=db --wait=true >/dev/null
kubectl $NS rollout status deploy/db --timeout=120s >/dev/null
until curl -fsS -o /dev/null "$URL/health" 2>/dev/null; do sleep 0.2; done
echo "new db Pod serving in $(since $T0) s; bed 3 now: $(bed_status 3)"
patch_bed 3 Occupied

echo "== Time to start the service (rollout restart of the app)"
probe_start
T0=$(now); kubectl $NS rollout restart deploy/bedboard >/dev/null
kubectl $NS rollout status deploy/bedboard --timeout=180s >/dev/null
echo "rolling restart of 2 Pods: $(since $T0) s (old Pods serve until new ones are ready)"
printf "rolling restart, "; probe_stop

echo "== Disk"
minikube ssh -- sudo crictl images 2>/dev/null </dev/null | grep -E 'bedboard-app|postgres' | awk '{print "image in cluster (compressed):", $1":"$2, $NF}'
docker image ls --format '{{.Repository}}:{{.Tag}} {{.Size}}' | grep -E '^(bedboard-app|postgres|gcr.io/k8s-minikube/kicbase):' \
    | grep -v '<none>' | awk '{print "in Docker on the VM (on disk):", $1, $2}'
DBPOD=$(kubectl $NS get pod -l app=db -o name)
echo "PVC pgdata used: $(kubectl $NS exec "$DBPOD" -- du -sh /var/lib/postgresql </dev/null | cut -f1)"

echo "== Memory when idle (10 s after the last test; crictl inside the node)"
sleep 10
for c in app postgres; do
    minikube ssh -- sudo crictl stats --label io.kubernetes.container.name=$c 2>/dev/null </dev/null \
        | tail -n +2 | awk -v c=$c '{print c, "container:", $4}'
done
echo "whole minikube node (cluster overhead incl. control plane): $(docker stats --no-stream --format '{{.MemUsage}}' minikube)"

echo "== Behaviour when the app is stopped (scale to 0)"
kubectl $NS scale deploy/bedboard --replicas=0 >/dev/null
kubectl $NS wait --for=delete pod -l app=bedboard --timeout=60s >/dev/null 2>&1
echo "HTTP with 0 replicas: $(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$URL/health") (000 = no answer)"
T0=$(now); kubectl $NS scale deploy/bedboard --replicas=2 >/dev/null
until [ "$(ready)" = "2" ]; do sleep 0.2; done
echo "back to 2 ready Pods in $(since $T0) s"
