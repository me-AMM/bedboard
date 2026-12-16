# Stage 4: Hybrid deployment

Each technique has one role. No new application code.

| Part | Runs on | Why it is placed there |
| --- | --- | --- |
| PostgreSQL | the VM from Stage 1 (system service, data on the VM disk) | Data needs one stable home that does not move when Pods are replaced, and is backed up every night (see Backups below) |
| App image | the image built in Stage 2 (`bedboard-app:1.1`) | Same tested artifact in every model |
| App | Kubernetes Deployment, 2 replicas, on minikube | The stateless part gets self-healing and one-command scaling |

The cluster reaches the database by the VM's host-only IP, `192.168.167.128`, port 5432. PostgreSQL listens on all interfaces (`listen_addresses = '*'`), because naming the host-only IP fails at boot if PostgreSQL starts before that interface has its address. Only the minikube network (`192.168.49.0/24`) is allowed in, by both `pg_hba.conf` and ufw.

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
bash deploy/vm/hybrid-db.sh                                  # PostgreSQL on the VM accepts the cluster network only
kubectl -n bedboard delete deployment/db service/db          # retire the in-cluster database, keep its PVC
kubectl apply -f k8s/hybrid/app-hybrid.yaml                  # same app, DB_HOST = VM IP
```

`deploy/k8s/hybrid.sh` does the same and then runs the tests below.

Back to Stage 3: `kubectl apply -f k8s/10-postgres.yaml -f k8s/20-app.yaml`. The PVC was kept, so the Stage 3 data is still there.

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
| Disk space used | App image in the cluster 50 MB (compressed); database data on the VM disk, about 64 MB |
| Memory used when idle | App Pods 80 MB each; PostgreSQL on the VM 61 MB (its service cgroup; shared with Stage 1); cluster node about 1 GB |
| Behaviour when the app is stopped | Pods replaced automatically; database outage handled by readiness, recovers on its own |
| Effort to run four copies | One command, `kubectl scale`; the database on the VM is unchanged |

## Backups

The database on the VM (used by Stages 1 and 4) is dumped every night at 02:15 VM time with `pg_dump`. The newest 7 dumps are kept in `/var/backups/bedboard`. A missed backup runs at the next boot.

```bash
bash deploy/vm/backup-setup.sh   # install the timer and take one backup now
bash deploy/vm/restore-test.sh   # restore the newest dump into a scratch database and compare
```

Restore test, 16 Dec 2026: the 9 KB dump restored in 0.49 s, with the same counts as the live database (5 wards, 60 beds, 4 status changes). The dumps stay on the VM's own disk, so they protect against a dropped table or bad change, not against losing the VM. Copy them off the VM for that.
