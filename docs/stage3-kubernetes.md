# Stage 3: Bed Board on Kubernetes

A local minikube cluster runs inside the Ubuntu VM (Docker driver, 2 CPU, 2.2 GB, Kubernetes v1.37.0). Everything lives in the `bedboard` namespace.

| Object | File | Purpose |
| --- | --- | --- |
| Namespace `bedboard` | `k8s/00-namespace.yaml` | keeps the project apart from other work |
| Secret `bedboard-db` | created from `.env`, not in the repo | database name, user, password |
| PVC `pgdata` (1 Gi), Deployment `db`, Service `db` | `k8s/10-postgres.yaml` | PostgreSQL 18 with persistent data |
| Deployment `bedboard` (2 replicas), Service `bedboard` (NodePort 30080) | `k8s/20-app.yaml` | the app image from Stage 2 |

Probes: readiness on `/health` (no traffic until the app and database answer), liveness on `/metrics` (restarts a hung app, does not depend on the database).

## Install and start (on the VM)

```bash
sudo snap install kubectl --classic --channel=1.36/stable
curl -LO https://storage.googleapis.com/minikube/releases/v1.39.0/minikube-linux-amd64 && sudo install minikube-linux-amd64 /usr/local/bin/minikube
bash deploy/k8s-vm-start.sh    # fetches the preload with 8 connections, then minikube start
bash deploy/vm/k8s-autostart.sh  # systemd unit: minikube starts at boot, stops cleanly at shutdown
```

## Deploy

```bash
minikube image load bedboard-app:1.1
kubectl apply -f k8s/00-namespace.yaml
kubectl -n bedboard create secret generic bedboard-db --from-env-file=.env
kubectl apply -f k8s/10-postgres.yaml -f k8s/20-app.yaml
```

The NodePort is only reachable inside the VM, so Nginx on the VM forwards port 8082 to it (`deploy/vm/nginx-k8s.conf`). Install that and open 8082 in ufw:

```bash
bash deploy/vm/k8s-proxy.sh
```

From the host: http://192.168.167.128:8082.

## Demo commands

```bash
kubectl -n bedboard get pods -o wide
kubectl -n bedboard delete pod <one bedboard Pod>      # self-healing: a new Pod replaces it
kubectl -n bedboard scale deploy/bedboard --replicas=4 # scaling with one command
```

## Results (`bash deploy/k8s/measure.sh`, 16 Dec 2026)

| Test | Result |
| --- | --- |
| Self-healing | Deleted one app Pod: back to 2 ready Pods in 4.2 s. 20 requests during the test, 0 failed |
| Scaling 2 -> 4 | 4 ready Pods in 3.8 s; 12 requests were spread over the Pods by the Service |
| Data on PVC | Bed 3 set to Cleaning, database Pod deleted: new Pod serving in 2.4 s, bed 3 still Cleaning |

| Measure | Kubernetes result |
| --- | --- |
| Time to start the service | Fresh deploy (incl. pulling PostgreSQL, measured by hand): 58 s. Deploy with the images already in the cluster (`measure.sh`): 5.0 s. Rolling restart of the app: 7.8 s with no downtime. First cluster start: several minutes (one-time downloads) |
| Disk space used | Images in the cluster (compressed): app 50 MB, PostgreSQL 123 MB. PVC data 63 MB. minikube base image 1.89 GB |
| Memory used when idle | App Pods 79 MB each, PostgreSQL 27 MB. The cluster node itself (control plane included): about 1 GB |
| Behaviour when the app is stopped | Scaled to 0: no answer. A deleted or crashed Pod is replaced automatically; back to 2 Pods in 4.0 s |
| Effort to run four copies | One command: `kubectl scale deploy/bedboard --replicas=4`. The Service balances traffic |

## Notes

- minikube's own downloader was very slow on our connection, so `deploy/k8s-vm-start.sh` fetches the 365 MB preload with `aria2c` (8 connections) and checks its MD5 first.
- The snap channel for kubectl stops at 1.36; that is within one minor version of the cluster (1.37), which Kubernetes supports.
