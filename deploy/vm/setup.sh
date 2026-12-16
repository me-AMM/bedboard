#!/usr/bin/env bash
# Stage 1: install Bed Board on one Ubuntu Server VM (app + Nginx + PostgreSQL).
# Run from the project folder on the VM:  bash deploy/vm/setup.sh
# Safe to run again: every step checks before it changes anything.
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
APP_USER="$(whoami)"
cd "$APP_DIR"
echo "== Project folder: $APP_DIR (user $APP_USER)"

# 1. Packages
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
    nginx postgresql python3 python3-venv python3-pip ufw > /dev/null

# 2. Secrets: create .env once with a random password (never printed, never committed)
if [ ! -f .env ]; then
    PW="$(openssl rand -hex 16)"
    sed "s/^DB_PASSWORD=.*/DB_PASSWORD=$PW/" .env.example > .env
    chmod 600 .env
    echo "== Created .env with a random database password"
fi
set -a; . ./.env; set +a

# 3. Database and user
sudo -u postgres psql -v ON_ERROR_STOP=1 -q <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$DB_USER') THEN
    CREATE ROLE $DB_USER LOGIN PASSWORD '$DB_PASSWORD';
  ELSE
    ALTER ROLE $DB_USER WITH PASSWORD '$DB_PASSWORD';
  END IF;
END \$\$;
SQL
if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'" | grep -q 1; then
    sudo -u postgres createdb -O "$DB_USER" "$DB_NAME"
fi
echo "== Database $DB_NAME ready"

# 4. Python environment and seed data
[ -d venv ] || python3 -m venv venv
venv/bin/pip install -q --upgrade pip
venv/bin/pip install -q -r requirements.txt
venv/bin/python seed.py

# 5. Gunicorn as a systemd service
sed -e "s#/home/way1/bedboard#$APP_DIR#g" -e "s#^User=.*#User=$APP_USER#" \
    deploy/vm/bedboard.service | sudo tee /etc/systemd/system/bedboard.service > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now bedboard
sudo systemctl restart bedboard
echo "== bedboard service: $(systemctl is-active bedboard)"

# 6. Nginx reverse proxy on port 80
sudo cp deploy/vm/nginx-bedboard.conf /etc/nginx/sites-available/bedboard
sudo ln -sf /etc/nginx/sites-available/bedboard /etc/nginx/sites-enabled/bedboard
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t -q
sudo systemctl reload nginx
echo "== nginx: $(systemctl is-active nginx)"

# 7. Firewall: SSH and HTTP only (allow rules first, so SSH is never cut)
sudo ufw allow 22/tcp > /dev/null
sudo ufw allow 80/tcp > /dev/null
sudo ufw --force enable > /dev/null
echo "== ufw: $(sudo ufw status | head -1)"

# 8. Check
sleep 2
curl -fsS http://127.0.0.1/health && echo
echo "== Done. On the host, open http://localhost:8080"
