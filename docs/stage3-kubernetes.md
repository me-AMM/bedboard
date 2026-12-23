# Stage 3: Bed Board on Kubernetes

> **Current setup (since 21 Dec 2026, image 1.9.2):** this stage runs on the Stages 1-3 VM `bedboard-s123` at https://192.168.167.141:3445 (port 3082 redirects; NodePort 30090, image 1.9.2, database inside the cluster), set up by `deploy/vm/s123-setup.sh`. The rest of this page describes the first setup on 192.168.167.128; its measurements come from that VM.

> **Since image 1.5 this stage is HTTPS only:** open https://192.168.167.128:8445 (port 8082 redirects). The VM's Nginx (`deploy/vm/nginx-k8s.conf`) terminates TLS in front of the NodePort. The steps below describe the original HTTP setup.

A local minikube cluster runs inside the Ubuntu VM (Docker driver, 2 CPU, 2.2 GB, Kubernetes v1.37.0). Everything lives in the `bedboard` namespace.

| Object | File | Purpose |
| --- | --- | --- |
| Namespace `bedboard` | `k8s/00-namespace.yaml` | keeps the project apart from other work |
| Secret `bedboard-db` | created from `.env`, not in the repo | database name, user, password |
| PVC `pgdata` (1 Gi), Deployment `db`, Service `db` | `k8s/10-postgres.yaml` | PostgreSQL 18 with persistent data |
| Deployment `bedboard` (2 replicas), Service `bedboard` (NodePort 30080) | `k8s/20-app.yaml` | the app image from Stage 2 |

Probes: readiness on `/health` (no traffic until the app and database answer), liveness on `/livez` (restarts a hung app; it never touches the database, so a database outage cannot cause restarts).

Graceful shutdown: each app Pod waits 5 s (`preStop`) before Gunicorn stops, so the Service has time to stop sending it traffic. Without it, requests failed when Pods were deleted or scaled down.

Security: the app runs as user 10001 (non-root), with a read-only root filesystem (only `/tmp` is writable, in memory), no Linux capabilities and no privilege escalation.

## Install and start (on the VM)

```bash
sudo snap install kubectl --classic --channel=1.36/stable
curl -LO https://storage.googleapis.com/minikube/releases/v1.39.0/minikube-linux-amd64 && sudo install minikube-linux-amd64 /usr/local/bin/minikube
bash deploy/k8s-vm-start.sh    # fetches the preload with 8 connections, then minikube start
bash deploy/vm/k8s-autostart.sh  # systemd unit: minikube starts at boot, stops cleanly at shutdown
```

## Deploy

```bash
minikube image load bedboard-app:1.2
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

Image `bedboard-app:1.2`. Times are the median of 3 runs (the three values in brackets). During each test the Service was polled about 15 times a second.

| Test | Result |
| --- | --- |
| Self-healing | Deleted one app Pod: back to 2 ready Pods in 4.6 s (4.6, 4.7, 4.3). 200 requests during the three tests, 0 failed |
| Scaling 2 -> 4 -> 2 | 4 ready Pods in 2.0 s (2.0, 2.0, 4.7); requests spread over the Pods by the Service. Scaling back to 2: 575 requests during the three tests, 0 failed |
| Rolling restart | 5.6 s (5.6, 5.6, 5.8); 239 requests during the three tests, 0 failed |
| Data on PVC | Bed 3 set to Cleaning, database Pod deleted: new Pod serving in 4.3 s (4.2, 4.3, 5.4), bed 3 still Cleaning |

Before the 5 s `preStop` pause was added, one run had 1 failed request when a Pod was deleted, and another a reset connection after scaling down.

| Measure | Kubernetes result |
| --- | --- |
| Time to start the service | Fresh deploy (incl. pulling PostgreSQL, one run by hand): 58 s. Deploy with the images already in the cluster: 4.9 s (3.2, 4.9, 5.5). Rolling restart of the app: 5.6 s with no failed requests. First cluster start: several minutes (one-time downloads) |
| Disk space used | Same images as Stage 2: app 50 MB, PostgreSQL 123 MB compressed (206 MB and 449 MB on disk). PVC data 63 MB. minikube base image 1.89 GB |
| Memory used when idle | App Pods 79 MB each, PostgreSQL 25 MB (`crictl stats` inside the node). The cluster node itself (control plane included): about 0.9 GB after a fresh start, about 1.6 GB right after these test runs |
| Behaviour when the app is stopped | Scaled to 0: no answer. A deleted or crashed Pod is replaced automatically; scaled back from 0, 2 Pods are ready in 4.0 s (4.0, 4.1, 4.0) |
| Effort to run four copies | One command: `kubectl scale deploy/bedboard --replicas=4`. The Service balances traffic |

## Notes

- minikube's own downloader was very slow on our connection, so `deploy/k8s-vm-start.sh` fetches the 365 MB preload with `aria2c` (8 connections) and checks its MD5 first.
- The snap channel for kubectl stops at 1.36; that is within one minor version of the cluster (1.37), which Kubernetes supports.
