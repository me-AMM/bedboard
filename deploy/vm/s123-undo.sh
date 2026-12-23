#!/bin/bash
# CLONE ONLY: undo deploy/vm/s123-setup.sh (Nginx, cert, ufw back; Stage 1-3 services stopped). Data volumes kept.
set -u; [ "$(hostname)" = "bedboard-s123" ] || { echo "STOP: not the clone"; exit 1; }
B=~/bb20-before/s123
sudo rm -f /etc/nginx/sites-enabled/bedboard-s123; sudo ln -sf /etc/nginx/sites-available/bedboard-stage4 /etc/nginx/sites-enabled/bedboard-stage4
sudo cp -a $B/ssl/. /etc/ssl/bedboard/; sudo nginx -t -q && sudo systemctl reload nginx
sudo systemctl disable --now bedboard; (cd ~/bedboard && docker compose -f compose.s123.yaml down)
kubectl -n bedboard scale deploy --all --replicas=0; sudo systemctl disable minikube; minikube stop
for p in 3080 3081 3082 3443 3444 3445; do for n in 192.168.96.0/24 192.168.167.0/24; do sudo ufw delete allow from $n to any port $p proto tcp >/dev/null 2>&1; done; done
echo "undone (1717 ufw rules not re-added; see $B/ufw.txt)"
