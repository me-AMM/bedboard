#!/usr/bin/env bash
# Puts the Nginx sites and firewall back as they were before https-install.sh.
# Afterwards Stage 2 needs its old port mapping back: restore compose.yaml (ports
# "192.168.167.128:8081:5000") and run: docker compose up -d app
set -euo pipefail
for site in bedboard bedboard-k8s; do
    f=/etc/nginx/sites-available/$site
    if [ -e "$f.before-https" ]; then sudo cp -p "$f.before-https" "$f"; echo "restored $site"; fi
done
sudo rm -f /etc/nginx/sites-enabled/bedboard-docker
sudo nginx -t
NET=$(cat /etc/nginx/.bedboard-hostonly-net 2>/dev/null || echo 192.168.167.0/24)
sudo ufw delete allow 443/tcp  >/dev/null || true
sudo ufw delete allow 8445/tcp >/dev/null || true
sudo ufw delete allow from "$NET" to any port 8081 proto tcp >/dev/null || true
sudo ufw delete allow from "$NET" to any port 8444 proto tcp >/dev/null || true
sudo systemctl reload nginx
echo "HTTPS is off again for Nginx. Now restore compose.yaml and run: docker compose up -d app"
