# Stage 4: Hybrid deployment

> **Since image 1.5 this stage is HTTPS only:** open https://192.168.167.128:8445 (port 8082 redirects). The VM's Nginx (`deploy/vm/nginx-k8s.conf`) terminates TLS in front of the NodePort. The steps below describe the original HTTP setup.

> **Current setup (images 1.6 to 1.9.2, live image `bedboard-app:1.9.2`):** the app runs on its own VM (minikube, 3 Pods, gunicorn 2 workers x 2 threads) behind Nginx on **https://192.168.167.140:1717**, and PostgreSQL 18 runs on a separate database VM (**192.168.167.150**, TLS only). Nginx adds DoS hardening (rate and connection limits, health-check cache, nftables, fail2ban; `deploy/vm/nginx-stage4.conf`, `dos.nft`, `fail2ban/`, switch with `bedboard-dos on|off`) and serves a designed 503 page when no Pod answers. Readiness uses `/livez` since image 1.8. The database VM is described in "Database VM (192.168.167.150)" below. Image 1.9 added the ward screen (`/screen`), live in-place updates (pages poll `/api/board/version` every 5 s, ETag/304) and full-ward alerts; times are shown in Africa/Cairo (`APP_TIMEZONE`). The rest of this page describes the first hybrid setup (database on the VM at 192.168.167.128) and its measurements.

Each technique has one role. No new application code.

| Part | Runs on | Why it is placed there |
| --- | --- | --- |
| PostgreSQL | the VM from Stage 1 (system service, data on the VM disk) | Data needs one stable home that does not move when Pods are replaced, and is backed up every night (see Backups below) |
| App image | the image built in Stage 2 (`bedboard-app:1.2`) | Same tested artifact in every model |
| App | Kubernetes Deployment, 2 replicas, on minikube | The stateless part gets self-healing and one-command scaling |

The cluster reaches the database by the VM's host-only IP, `192.168.167.128`, port 5432. PostgreSQL listens on all interfaces (`listen_addresses = '*'`), because naming the host-only IP fails at boot if PostgreSQL starts before that interface has its address. Only the minikube network (`192.168.49.0/24`) is allowed in, by both `pg_hba.conf` and ufw.

Design choice: the brief's "accepted alternative" is used. The minikube cluster runs inside the VM (Docker driver), so the "VM IP" is the VM's own host-only address. This needs the TA's agreement in Week 11.

![Hybrid architecture, current setup](hybrid-architecture.png)

*Current setup: app VM 192.168.167.140 and database VM 192.168.167.150. The first setup described below (database on 192.168.167.128) is in [hybrid-architecture-first-setup.png](hybrid-architecture-first-setup.png).*

## Database VM (192.168.167.150)

Read from the VM on 23 Dec 2026 (read-only scan, no passwords). Ubuntu Server 26.04, 2 vCPU, 1.6 GB RAM, 16 GB disk, one adapter on the host-only network.

| Part | Setting | Why |
| --- | --- | --- |
| PostgreSQL 18 | `listen_addresses = '192.168.167.150'`, port 5432 (settings in `conf.d/90-bedboard.conf`) | Listens on the host-only address only |
| TLS | `ssl = on`, `ssl_min_protocol_version = TLSv1.2`, self-signed certificate `CN=bedboard-db.lab` (IP 192.168.167.150, valid to Dec 2028) | The app connects with `PGSSLMODE=require`; live connections use TLS 1.3 |
| Who may connect (`pg_hba.conf`) | `hostssl bedboard bedboard 192.168.167.140/32 scram-sha-256`; locally only `postgres` (peer) | Only the app VM, only over TLS, only the `bedboard` user and database. Pod traffic leaves the app VM through NAT, so the database sees every Pod as 192.168.167.140 |
| Passwords | `password_encryption = scram-sha-256` | The role's password is stored as a SCRAM hash |
| Connection limits | `max_connections = 50`; role `bedboard` limited to 25 | 3 Pods x 2 workers x 3 = 18 in use at most, 24 at 4 Pods |
| Firewall (ufw) | Default deny in; 5432 only from 192.168.167.140; SSH only from the lab networks | A second check besides `pg_hba.conf` |
| Other settings | `authentication_timeout = 10s`, TCP keepalives, slow-query log (500 ms) | Drops half-open logins and dead connections |
| Backups | `bedboard-backup.timer`, nightly | See Backups below |

The `bedboard_test` database and its `pg_hba.conf` line (also from 192.168.167.140 only) are for the unit tests; remove both when the tests are no longer run there.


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

Image `bedboard-app:1.2`. Times are the median of 3 runs (the three values in brackets); each run started from Stage 3.

| Test | Result |
| --- | --- |
| Hybrid rollout | Ready in 8.1 s (9.4, 8.1, 8.1); Pods see `DB_HOST=192.168.167.128` |
| Same data everywhere | Bed 4 set to Cleaning through Kubernetes; the Stage 1 app on the VM shows Cleaning too |
| Data after deleting all app Pods | 2 new Pods ready in 4.7 s (4.6, 4.8, 4.7); bed 4 still Cleaning |
| Scaling 2 -> 4 | 4 ready Pods in 4.8 s (4.2, 4.8, 4.9) |
| Database stopped | Readiness probes fail and Kubernetes takes the Pods out of the Service, so users get Nginx's 502 page until it is back. Liveness does not restart them (0 restarts) |
| Database started again | Service answering 2.3 s later (2.5, 2.3, 2.3), no manual action |
| Database unreachable for 40 s (ufw drops the cluster's packets) | Pods taken out of the Service, 0 restarts in all 3 runs: liveness uses `/livez`, which never touches the database. Service back 0.8 s (0.6, 0.8, 1.0) after the database is reachable again |

| Measure | Hybrid result |
| --- | --- |
| Time to start the service | Rollout to ready: 8.1 s (database already running on the VM) |
| Disk space used | App image in the cluster 50 MB (compressed); database data on the VM disk, about 64 MB |
| Memory used when idle | App Pods 80 MB each; PostgreSQL on the VM 61 MB when warm (Stage 1 measurement, same server), 23 MB right after the test restarts it; cluster node 0.9 to 1.6 GB |
| Behaviour when the app is stopped | Pods replaced automatically; database outage handled by readiness, recovers on its own |
| Effort to run four copies | One command, `kubectl scale`; the database on the VM is unchanged |

## Backups

The database on the VM (used by Stages 1 and 4) is dumped every night at 02:15 VM time with `pg_dump`. The newest 7 dumps are kept in `/var/backups/bedboard`. A missed backup runs at the next boot.

```bash
bash deploy/vm/backup-setup.sh   # install the timer and take one backup now
bash deploy/vm/restore-test.sh   # restore the newest dump into a scratch database and compare
```

Restore test, 16 Dec 2026: the 9 KB dump restored in 0.49 s, with the same counts as the live database (5 wards, 60 beds, 4 status changes). The dumps stay on the VM's own disk, so they protect against a dropped table or bad change, not against losing the VM. Copy them off the VM for that.
