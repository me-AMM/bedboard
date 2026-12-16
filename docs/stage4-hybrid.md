# Stage 4: Hybrid deployment

Each technique has one role. No new application code.

| Part | Runs on | Why it is placed there |
| --- | --- | --- |
| PostgreSQL | the VM from Stage 1 (system service, data on the VM disk) | Data needs one stable home that is backed up with the VM and does not move when Pods are replaced |
| App image | the image built in Stage 2 (`bedboard-app:1.1`) | Same tested artifact in every model |
| App | Kubernetes Deployment, 2 replicas, on minikube | The stateless part gets self-healing and one-command scaling |

The cluster reaches the database by the VM's host-only IP, `192.168.167.128`, port 5432. Only the minikube network (`192.168.49.0/24`) is allowed, by both `pg_hba.conf` and ufw.

Design choice: the brief's "accepted alternative" is used. The minikube cluster runs inside the VM (Docker driver), so the "VM IP" is the VM's own host-only address. This needs the TA's agreement in Week 11.

![Hybrid architecture](hybrid-architecture.png)

Screenshots of every stage are in `docs/screenshots/`.

```text
 Host browser ──► VM :8082 (Nginx) ──► minikube NodePort 30080 ──► app Pods x2
                                                                     │
                                         192.168.167.128:5432 ◄──────┘
                                         PostgreSQL on the VM (Stage 1)
```

## Switch the cluster to hybrid (on the VM)

```bash
bash deploy/vm/hybrid-db.sh                 # PostgreSQL listens on the host-only IP, for the cluster only
kubectl delete -f k8s/10-postgres.yaml      # retire the in-cluster database
kubectl apply -f k8s/hybrid/app-hybrid.yaml # same app, DB_HOST = VM IP
```

Back to Stage 3: `kubectl apply -f k8s/10-postgres.yaml -f k8s/20-app.yaml`.

## Results (`bash deploy/k8s/hybrid.sh`, 16 Dec 2026)

| Test | Result |
| --- | --- |
| Hybrid rollout | Ready in 8.1 s; Pods see `DB_HOST=192.168.167.128` |
| Same data everywhere | Bed 4 set to Cleaning through Kubernetes; the Stage 1 app on the VM shows Cleaning too |
| Data after deleting all app Pods | 2 new Pods ready in 4.6 s; bed 4 still Cleaning |
| Scaling 2 -> 4 | 4 ready Pods in 2.0 s |
| Database stopped | Readiness probes fail, Kubernetes takes the Pods out of the Service: no answer instead of errors. Liveness does not restart them (0 restarts) |
| Database started again | Service answering 2.3 s later, no manual action |

| Measure | Hybrid result |
| --- | --- |
| Time to start the service | Rollout to ready: 8.1 s (database already running on the VM) |
| Disk space used | App image in the cluster 50 MB (compressed); database data on the VM disk, about 42 MB |
| Memory used when idle | App Pods 80 MB each; PostgreSQL on the VM 185 MB (shared with Stage 1); cluster node about 1 GB |
| Behaviour when the app is stopped | Pods replaced automatically; database outage handled by readiness, recovers on its own |
| Effort to run four copies | One command, `kubectl scale`; the database on the VM is unchanged |
