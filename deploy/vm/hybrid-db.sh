#!/usr/bin/env bash
# Stage 4: let the Kubernetes cluster reach PostgreSQL on this VM.
# Opens PostgreSQL to the minikube network only.
set -euo pipefail
CLUSTER_NET=${CLUSTER_NET:-192.168.49.0/24}   # minikube's Docker network
PGVER=$(ls /etc/postgresql | sort -V | tail -1)
CONF=/etc/postgresql/$PGVER/main

# Listen on all interfaces. Naming the host-only IP here fails at boot when PostgreSQL
# starts before that interface has its address (it then listens on localhost only).
# Access is still limited: pg_hba.conf and ufw below allow only the cluster network.
echo "listen_addresses = '*'" | sudo tee "$CONF/conf.d/bedboard-hybrid.conf" >/dev/null
LINE="host    bedboard    bedboard    $CLUSTER_NET    scram-sha-256"
sudo grep -qF "$LINE" "$CONF/pg_hba.conf" || echo "$LINE" | sudo tee -a "$CONF/pg_hba.conf" >/dev/null
sudo systemctl restart postgresql
sudo ufw allow from "$CLUSTER_NET" to any port 5432 proto tcp >/dev/null
echo "PostgreSQL $PGVER listening on: $(sudo ss -ltnH 'sport = :5432' | awk '{print $4}' | tr '\n' ' ')"
echo "ufw 5432 rule: $(sudo ufw status | grep 5432)"
