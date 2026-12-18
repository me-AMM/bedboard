#!/usr/bin/env bash
# Makes the self-signed certificate that Nginx uses for HTTPS on every stage.
# Safe to run again: an existing certificate is kept. Run on the VM:
#   bash deploy/vm/tls-cert.sh
# Browsers show a warning for a self-signed certificate; that is expected on this lab network.
set -euo pipefail
DIR=/etc/ssl/bedboard
if sudo test -f "$DIR/bedboard.crt"; then
    echo "certificate already exists, kept: $DIR/bedboard.crt"
else
    sudo mkdir -p "$DIR"
    sudo openssl req -x509 -newkey rsa:2048 -nodes -days 730 \
        -keyout "$DIR/bedboard.key" -out "$DIR/bedboard.crt" -subj "/CN=bedboard.lab" \
        -addext "subjectAltName=IP:192.168.167.140,IP:192.168.96.140,IP:127.0.0.1,DNS:localhost" 2>/dev/null
    sudo chmod 600 "$DIR/bedboard.key"
    sudo chmod 644 "$DIR/bedboard.crt"
    echo "certificate created: $DIR/bedboard.crt (valid 730 days)"
fi
sudo openssl x509 -in "$DIR/bedboard.crt" -noout -subject -enddate -fingerprint -sha256 -ext subjectAltName
