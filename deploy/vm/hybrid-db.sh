#!/usr/bin/env bash
# Stage 4: let the Kubernetes cluster reach PostgreSQL on this VM.
# Opens PostgreSQL on the host-only IP, for the minikube network only.
set -euo pipefail
VM_IP=${VM_IP:-192.168.167.128}
CLUSTER_NET=${CLUSTER_NET:-192.168.49.0/24}   # minikube's Docker network
PGVER=$(ls /etc/postgresql | sort -V | tail -1)
CONF=/etc/postgresql/$PGVER/main

echo "listen_addresses = 'localhost,$VM_IP'" | sudo tee "$CONF/conf.d/bedboard-hybrid.conf" >/dev/null
LINE="host    bedboard    bedboard    $CLUSTER_NET    scram-sha-256"
sudo grep -qF "$LINE" "$CONF/pg_hba.conf" || echo "$LINE" | sudo tee -a "$CONF/pg_hba.conf" >/dev/null
sudo systemctl restart postgresql
sudo ufw allow from "$CLUSTER_NET" to any port 5432 proto tcp >/dev/null
echo "PostgreSQL $PGVER listening on: $(sudo ss -ltnH 'sport = :5432' | awk '{print $4}' | tr '\n' ' ')"
echo "ufw 5432 rule: $(sudo ufw status | grep 5432)"
