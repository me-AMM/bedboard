# Bed Board: One Service, Four Ways

CET322 Introduction to Cloud Computing course project, Track C (Healthcare).
A small hospital bed availability service (Flask + PostgreSQL), deployed on a VM, in containers, on Kubernetes and as a hybrid.
Synthetic data only: no real patient information.

## What it does

- Shows every ward's beds as Free, Occupied or Cleaning, with free-bed counts.
- Staff change a bed's status; every change is recorded with its time (`bed_events`).
- JSON API: `GET /api/beds?ward=&status=`, `GET /api/summary`, `PATCH /api/beds/<id>` with `{"status": "Free"}`.
- `/health` (checks the database; used for readiness), `/livez` (never touches the database; used for liveness) and `/metrics` (Prometheus text format).

## Where each model runs (all on one Ubuntu VM, host-only IP 192.168.167.128)

| Model | Open from the host | Guide |
| --- | --- | --- |
| 1. VM (Nginx + Gunicorn + PostgreSQL) | http://localhost:8080 | `docs/stage1-vm.md` |
| 2. Containers (Docker Compose) | http://192.168.167.128:8081 | `docs/stage2-containers.md` |
| 3. Kubernetes (minikube) | http://192.168.167.128:8082 | `docs/stage3-kubernetes.md` |
| 4. Hybrid (app on Kubernetes, DB on the VM) | http://192.168.167.128:8082 | `docs/stage4-hybrid.md` |

Stages 3 and 4 share the cluster and port 8082; `docs/stage4-hybrid.md` shows how to switch between them. The four-way comparison is in `docs/comparison.md`.

## Layout

| Path | Purpose |
| --- | --- |
| `app.py`, `seed.py`, `templates/` | The app, seed data (5 wards, 60 beds) and web page |
| `Dockerfile`, `docker-entrypoint.sh`, `compose.yaml` | Stage 2 image and containers |
| `k8s/` | Stage 3 manifests; `k8s/hybrid/` for Stage 4 |
| `deploy/vm/` | VM setup, systemd units, Nginx configs, fixed IPs, minikube start at boot, Stage 4 database access, nightly backups and restore test |
| `deploy/docker/`, `deploy/k8s/` | Test and measurement scripts |
| `.env.example` | Settings template; copy to `.env` (never committed) |

## Status

- [x] Stage 1: virtual machine
- [x] Stage 2: containers
- [x] Stage 3: Kubernetes
- [x] Stage 4: hybrid
