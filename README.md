# Bed Board: One Service, Four Ways

CET322 Introduction to Cloud Computing course project, Track C (Healthcare).
A small hospital bed availability service (Flask + PostgreSQL), deployed on a VM, in containers, on Kubernetes and as a hybrid.
Synthetic data only: no real patient information.

## What it does

- Shows every ward's beds as Free, Occupied or Cleaning, with free-bed counts.
- Staff change a bed's status; every change is recorded with its time (`bed_events`).
- JSON API: `GET /api/beds?ward=&status=`, `GET /api/summary`, `PATCH /api/beds/<id>` with `{"status": "Free"}`.
- `/health` (checks the database) and `/metrics` (Prometheus text format).

## Layout

| Path | Purpose |
| --- | --- |
| `app.py` | Flask app and API; reads DB settings from environment variables |
| `seed.py` | Loads 5 wards and 60 synthetic beds (only into an empty database) |
| `templates/index.html` | The web page |
| `.env.example` | Settings template; copy to `.env` (never committed) |
| `deploy/vm/` | Stage 1: setup script, systemd unit, Nginx config, measurement script |
| `docs/stage1-vm.md` | Stage 1 guide and measurements |

## Status

- [x] Stage 1: virtual machine
- [x] Stage 2: containers (`docs/stage2-containers.md`)
- [ ] Stage 3: Kubernetes
- [ ] Stage 4: hybrid
