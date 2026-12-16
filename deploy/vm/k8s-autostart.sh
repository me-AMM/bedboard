#!/usr/bin/env bash
# Start minikube when the VM boots, so Stages 3 and 4 come back without a manual step.
# Run on the VM after the first `bash deploy/k8s-vm-start.sh`:
#   bash deploy/vm/k8s-autostart.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

sed -e "s#^User=.*#User=$(whoami)#" -e "s#/home/way1#$HOME#g" \
    -e "s#/usr/local/bin/minikube#$(command -v minikube)#g" deploy/vm/minikube.service \
    | sudo tee /etc/systemd/system/minikube.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable minikube.service 2>/dev/null
echo "minikube.service: $(systemctl is-enabled minikube.service) (runs minikube start at boot, minikube stop at shutdown)"
