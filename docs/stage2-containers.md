# Stage 2: Bed Board in containers

> **Current setup (since 21 Dec 2026, image 1.9.2):** this stage runs on the Stages 1-3 VM `bedboard-s123` at https://192.168.167.141:3444 (port 3081 redirects; the app container is on 127.0.0.1:5091), set up by `deploy/vm/s123-setup.sh`. The rest of this page describes the first setup on 192.168.167.128; its measurements come from that VM.

> **Since image 1.5 this stage is HTTPS only:** open https://192.168.167.128:8444 (port 8081 redirects). The container is published on 127.0.0.1:5081 and the VM's Nginx (`deploy/vm/nginx-docker.conf`) is the HTTPS front. The steps below describe the original HTTP setup.

Two containers on one user-defined Docker network, `bed-net`, running with Docker Engine inside the Ubuntu VM. The app reaches the database by its container name, `db`. Data lives in the named volume `pgdata`, so it survives container removal.

| Container | Image | Port | Storage |
| --- | --- | --- | --- |
| `app` | `bedboard-app:1.2`, built from our `Dockerfile` on `python:3.12-slim`, runs as non-root user 10001 | VM 8081 -> 5000 | none (stateless) |
| `db` | `postgres:18-alpine` | 5432, internal only | volume `pgdata` |

On start the app container runs `seed.py` (waits for the database, creates tables, loads seed data only if empty), then Gunicorn.

## Install Docker Engine on the VM

```bash
sudo apt-get install -y docker.io docker-compose-v2
sudo usermod -aG docker $USER     # log out and back in after this
```

## Run with Docker Compose (on the VM, in ~/bedboard)

```bash
docker compose up -d --build      # uses the same .env as Stage 1
```

Open http://192.168.167.128:8081 from the host (host-only IP).

## Run with plain docker commands (same result)

```bash
docker network create bed-net
docker volume create pgdata
set -a; . ./.env; set +a
docker run -d --name db --network bed-net -e POSTGRES_DB=$DB_NAME -e POSTGRES_USER=$DB_USER \
  -e POSTGRES_PASSWORD=$DB_PASSWORD -v pgdata:/var/lib/postgresql postgres:18-alpine
docker build -t bedboard-app:1.2 .
docker run -d --name app --network bed-net --env-file .env -e DB_HOST=db -p 192.168.167.128:8081:5000 bedboard-app:1.2
```

## Measurements (`bash deploy/docker/measure.sh` on the VM)

Measured 16 Dec 2026, Docker Engine 29.1 inside the VM (8 vCPU, 6 GB RAM), image `bedboard-app:1.2`. Times are the median of 3 runs.

| Measure | Containers result |
| --- | --- |
| Time to start the service | `compose up` to healthy (images already on the VM): 4.2 s (4.2, 4.2, 4.2). First start incl. image build and pulls: 103 s (one run). App container restart: 1.6 s (1.6, 1.6, 1.6) |
| Disk space used | App image 206 MB on disk (50 MB compressed), `postgres:18-alpine` 449 MB on disk (123 MB compressed), volume `pgdata` 63 MB |
| Memory used when idle | app 74 MB, db 25 MB (`docker stats`, same in all 3 runs within 1 MB) |
| Behaviour when the app is stopped | `docker stop app`: no answer on 8081 until `docker start app`. Crash (Gunicorn stopped from inside): restarted by Docker (`restart: unless-stopped`) in 0.5 s (0.5, 0.5, 0.6) |
| Effort to run four copies | Manual: four `docker run` commands on four ports, or `docker compose up --scale app=4` after removing the fixed name and port, plus a load balancer in front |

Data check: bed 2 set to Cleaning, then `docker compose down` and `up -d`: bed 2 is still Cleaning (the volume kept the data).

## Notes

- PostgreSQL 18 images keep data under `/var/lib/postgresql`, so the volume is mounted there, not at `.../data`.
- Compose prefixes names with the project name, so Docker lists the volume as `bedboard_pgdata` and the network as `bedboard_bed-net`.
- The password is only in `.env`, which `.gitignore` and `.dockerignore` both exclude.
- From image 1.5 the container is published on `127.0.0.1:5081` only. Nginx on the VM (`deploy/vm/nginx-docker.conf`) answers on the host-only IP: HTTPS on 8444, and 8081 redirects to it. Nginx honours ufw, so 8081 and 8444 are allowed from the host-only network only. (Before 1.5 Docker published `192.168.167.128:8081` directly, which bypasses ufw.)
- Both images are pinned by digest (`Dockerfile`, `compose.yaml`) and `requirements.txt` pins exact versions, so a rebuild gives the same packages.
