#!/usr/bin/env bash
# Turns on HTTPS for Stages 1 to 4 (Nginx on the VM). Run on the VM, in this order:
#   bash deploy/vm/tls-cert.sh
#   docker compose up -d app        # Stage 2 container moves to 127.0.0.1:5081 and frees port 8081
#   bash deploy/vm/https-install.sh
# Undo: bash deploy/vm/https-undo.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

sudo test -f /etc/ssl/bedboard/bedboard.crt || { echo "no certificate yet: run deploy/vm/tls-cert.sh first"; exit 1; }
if docker ps --format '{{.Ports}}' | grep -q '192.168.167.128:8081'; then
    echo "the Stage 2 container still publishes port 8081. Run: docker compose up -d app"; exit 1
fi

# Keep the old site files once, so https-undo.sh can put them back.
for site in bedboard bedboard-k8s; do
    f=/etc/nginx/sites-available/$site
    if [ -f "$f" ] && [ ! -e "$f.before-https" ]; then sudo cp -p "$f" "$f.before-https"; fi
done
sudo cp deploy/vm/nginx-bedboard.conf /etc/nginx/sites-available/bedboard
sudo cp deploy/vm/nginx-k8s.conf      /etc/nginx/sites-available/bedboard-k8s
sudo cp deploy/vm/nginx-docker.conf   /etc/nginx/sites-available/bedboard-docker
sudo ln -sf /etc/nginx/sites-available/bedboard        /etc/nginx/sites-enabled/bedboard
sudo ln -sf /etc/nginx/sites-available/bedboard-k8s    /etc/nginx/sites-enabled/bedboard-k8s
sudo ln -sf /etc/nginx/sites-available/bedboard-docker /etc/nginx/sites-enabled/bedboard-docker
sudo nginx -t

# Firewall. Stage 2 stays limited to the host-only network.
CIDR=$(ip -4 -o addr show | awk '$4 ~ /^192\.168\.167\.128\// {print $4}' | head -1)
NET=$(python3 -c "import ipaddress,sys; print(ipaddress.ip_interface(sys.argv[1]).network)" "${CIDR:-192.168.167.128/24}")
sudo ufw allow 443/tcp  >/dev/null
sudo ufw allow 8445/tcp >/dev/null
sudo ufw allow from "$NET" to any port 8081 proto tcp >/dev/null
sudo ufw allow from "$NET" to any port 8444 proto tcp >/dev/null
echo "$NET" | sudo tee /etc/nginx/.bedboard-hostonly-net >/dev/null   # remembered for https-undo.sh

sudo systemctl reload nginx
sleep 1
echo "HTTPS: Stage 1 https://192.168.167.128  Stage 2 :8444  Stage 3/4 :8445 (HTTP ports 80, 8081, 8082 redirect)"
