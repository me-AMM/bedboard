#!/usr/bin/env bash
# Stages 3 and 4: the minikube NodePort is only reachable inside the VM, so Nginx
# forwards VM port 8082 to it. Run on the VM once minikube is up:
#   bash deploy/vm/k8s-proxy.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

NODE_IP=$(minikube ip)
grep -qF "server $NODE_IP:30080;" deploy/vm/nginx-k8s.conf || {
    echo "minikube IP is $NODE_IP: change the upstream in deploy/vm/nginx-k8s.conf to match"
    exit 1
}

sudo cp deploy/vm/nginx-k8s.conf /etc/nginx/sites-available/bedboard-k8s
sudo ln -sf /etc/nginx/sites-available/bedboard-k8s /etc/nginx/sites-enabled/bedboard-k8s
sudo nginx -t -q
sudo systemctl reload nginx
sudo ufw allow 8082/tcp >/dev/null

sleep 1
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8082/health || true)
echo "port 8082 -> $NODE_IP:30080, /health answers HTTP $code"
