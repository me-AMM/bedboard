#!/bin/bash
# CLONE ONLY (bedboard-s123, 192.168.167.141). Bed Board 1.9.2 as Stages 1, 2 and 3 on one VM.
#   Stage 1 VM     : https://192.168.167.141:3443  (http 3080 redirects)  gunicorn 127.0.0.1:5000 + local PostgreSQL
#   Stage 2 Docker : https://192.168.167.141:3444  (http 3081 redirects)  app 127.0.0.1:5091, db container + volume
#   Stage 3 k8s    : https://192.168.167.141:3445  (http 3082 redirects)  minikube NodePort 30090, 2 replicas, db in cluster
# Stage 4 (1717) is switched off on this VM. Backups: ~/bb20-before/s123/. Run on the clone: bash deploy/vm/s123-setup.sh
# Downloads (needs internet on ens33): postgres:18-alpine ~125 MB (Docker, and minikube if missing), pip/apt cache hits likely.
set -euo pipefail
[ "$(hostname)" = "bedboard-s123" ] || { echo "STOP: this is $(hostname), not the clone"; exit 1; }
IP=192.168.167.141; TAG=bedboard-app:1.9.2; B=~/bb20-before/s123
cd ~/bedboard; mkdir -p $B
step() { echo; echo "##### $*"; }

step "0 backups"
sudo cp -a /etc/nginx/sites-available $B/ ; ls -l /etc/nginx/sites-enabled > $B/sites-enabled.txt
sudo cp -a /etc/ssl/bedboard $B/ssl ; sudo ufw status numbered > $B/ufw.txt
sudo chown -R way1: $B

step "1 Stage 1: local PostgreSQL"
read V N _ < <(pg_lsclusters -h | head -1) || true
if [ ! -x /usr/lib/postgresql/18/bin/initdb ] && [ -z "$(pg_lsclusters -h)" ]; then
  echo "PostgreSQL 18 server missing: installing postgresql (~20 MB)"
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq postgresql >/dev/null
  read V N _ < <(pg_lsclusters -h | head -1) || true
fi
if [ -z "${V:-}" ]; then V=$(ls /usr/lib/postgresql | sort -n | tail -1); N=main; sudo pg_createcluster $V $N >/dev/null; fi
echo auto | sudo tee /etc/postgresql/$V/$N/start.conf >/dev/null
sudo systemctl enable --now postgresql@$V-$N >/dev/null 2>&1; sudo systemctl start postgresql@$V-$N
pg_lsclusters
set -a; . ./.env; set +a
sudo -u postgres psql -v ON_ERROR_STOP=1 -q <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$DB_USER') THEN CREATE ROLE $DB_USER LOGIN PASSWORD '$DB_PASSWORD';
  ELSE ALTER ROLE $DB_USER WITH PASSWORD '$DB_PASSWORD'; END IF; END \$\$;
SQL
sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'" | grep -q 1 || sudo -u postgres createdb -O "$DB_USER" "$DB_NAME"
[ -d venv ] || python3 -m venv venv
venv/bin/pip install -q -r requirements.txt
DB_HOST=localhost venv/bin/python seed.py | tail -2

step "2 Stage 1: gunicorn service"
sed -e "s#/home/way1/bedboard#$HOME/bedboard#g" deploy/vm/bedboard.service | sudo tee /etc/systemd/system/bedboard.service >/dev/null
sudo systemctl daemon-reload; sudo systemctl enable --now bedboard >/dev/null 2>&1; sudo systemctl restart bedboard
sleep 2; echo "bedboard: $(systemctl is-active bedboard), /health: $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:5000/health)"

step "3 Stage 2: image $TAG + compose (app on 127.0.0.1:5091)"
docker build -q -t $TAG . | tail -1
sed -e "s#image: bedboard-app:.*#image: $TAG#" -e 's#"127.0.0.1:5081:5000"#"127.0.0.1:5091:5000"#' compose.yaml > compose.s123.yaml
grep -nE 'image: bedboard|5091' compose.s123.yaml
docker compose -f compose.s123.yaml up -d 2>&1 | tail -3
for i in $(seq 30); do curl -sf -o /dev/null http://127.0.0.1:5091/health && break; sleep 2; done
echo "stage2 /health: $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:5091/health)"

step "4 Stage 3: minikube (old Stage 4 namespace is deleted on this clone)"
minikube start 2>&1 | grep -E 'Done|Error|error' || true
kubectl delete ns bedboard --ignore-not-found --wait=true | tail -1
minikube image load $TAG
kubectl apply -f k8s/00-namespace.yaml >/dev/null
kubectl -n bedboard create secret generic bedboard-db --from-env-file=.env >/dev/null
kubectl apply -f k8s/10-postgres.yaml >/dev/null
sed -e "s#image: bedboard-app:.*#image: $TAG#" -e 's#nodePort: 30080#nodePort: 30090#' k8s/20-app.yaml > k8s/20-app.s123.yaml
kubectl apply -f k8s/20-app.s123.yaml >/dev/null
kubectl -n bedboard rollout status deploy/db --timeout=180s | tail -1
kubectl -n bedboard rollout status deploy/bedboard --timeout=180s | tail -1
kubectl -n bedboard get pods -o wide | awk '{print $1, $2, $3}'
sudo systemctl enable minikube >/dev/null 2>&1 || true
NODE=$(minikube ip)

step "5 TLS certificate for $IP"
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 730 -keyout /etc/ssl/bedboard/bedboard.key -out /etc/ssl/bedboard/bedboard.crt \
  -subj "/CN=bedboard-s123.lab" -addext "subjectAltName=IP:$IP,IP:192.168.96.141,IP:127.0.0.1,DNS:localhost" 2>/dev/null
sudo chmod 600 /etc/ssl/bedboard/bedboard.key

step "6 Nginx: 3080-3082 / 3443-3445, Stage 4 site off"
site() { # http https upstream
cat <<NG
server { listen $1; location / { return 301 https://$IP:$2\$request_uri; } }
server {
    listen $2 ssl;
    ssl_certificate /etc/ssl/bedboard/bedboard.crt; ssl_certificate_key /etc/ssl/bedboard/bedboard.key;
    ssl_protocols TLSv1.2 TLSv1.3;
    location / { proxy_pass http://$3; proxy_set_header Host \$host; proxy_set_header X-Real-IP \$remote_addr;
                 proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for; proxy_set_header X-Forwarded-Proto https; }
}
NG
}
{ echo "# bedboard-s123: Stages 1-3 (generated by deploy/vm/s123-setup.sh)"
  site 3080 3443 127.0.0.1:5000; site 3081 3444 127.0.0.1:5091; site 3082 3445 $NODE:30090; } | sudo tee /etc/nginx/sites-available/bedboard-s123 >/dev/null
sudo rm -f /etc/nginx/sites-enabled/bedboard-stage4 /etc/nginx/sites-enabled/default
sudo ln -sf /etc/nginx/sites-available/bedboard-s123 /etc/nginx/sites-enabled/bedboard-s123
sudo nginx -t -q && sudo systemctl reload nginx

step "7 ufw"
for p in 3080 3081 3082 3443 3444 3445; do for n in 192.168.96.0/24 192.168.167.0/24; do sudo ufw allow from $n to any port $p proto tcp >/dev/null; done; done
for n in 192.168.96.0/24 192.168.167.0/24; do sudo ufw delete allow from $n to any port 1717 proto tcp >/dev/null 2>&1 || true; done
sudo ufw status | grep -E '^(22|30|1717)' | sort -u

step "8 check"
for p in 3443 3444 3445; do echo "https://$IP:$p/health -> $(curl -sk -o /dev/null -w '%{http_code}' https://$IP:$p/health)"; done
echo "http 3080 -> $(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' http://$IP:3080/)"
echo DONE
