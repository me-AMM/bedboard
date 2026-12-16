# Stage 2: Bed Board in containers

Two containers on one user-defined Docker network, `bed-net`. The app reaches the database by its container name, `db`. Data lives in the named volume `pgdata`, so it survives container removal.

| Container | Image | Port | Storage |
| --- | --- | --- | --- |
| `app` | `bedboard-app:1.0`, built from our `Dockerfile` on `python:3.12-slim`, runs as non-root user 10001 | host 8081 -> 5000 | none (stateless) |
| `db` | `postgres:18-alpine` | 5432, internal only | volume `pgdata` |

On start the app container runs `seed.py` (waits for the database, creates tables, loads seed data only if empty), then Gunicorn.

## Run with Docker Compose

```powershell
copy .env.example .env      # then set DB_PASSWORD to a random value
docker compose up -d --build
```

Open http://localhost:8081.

## Run with plain docker commands (same result)

```powershell
docker network create bed-net
docker volume create pgdata
docker run -d --name db --network bed-net --env-file .env `
  -e POSTGRES_DB=bedboard -e POSTGRES_USER=bedboard -e POSTGRES_PASSWORD=<DB_PASSWORD from .env> `
  -v pgdata:/var/lib/postgresql postgres:18-alpine
docker build -t bedboard-app:1.0 .
docker run -d --name app --network bed-net --env-file .env -e DB_HOST=db -p 8081:5000 bedboard-app:1.0
```

## Measurements (`deploy\docker\measure.ps1`)

Measured 16 Dec 2026, Docker Desktop 29.9 on Windows (WSL2), images already pulled.

| Measure | Containers result |
| --- | --- |
| Time to start the service | `compose up` to healthy: 4.0 s (first ever start incl. image pull: 45 s). App container restart: 1.5 s |
| Disk space used | App image 206 MB, `postgres:18-alpine` image 449 MB, volume `pgdata` 63 MB |
| Memory used when idle | app 76 MB, db 30 MB |
| Behaviour when the app is stopped | `docker stop app`: no answer on 8081 until `docker start app`. Crash (Gunicorn killed): restarted by Docker (`restart: unless-stopped`) in 0.2 s |
| Effort to run four copies | Possible but manual: four `docker run` commands on four host ports, or `docker compose up --scale app=4` after removing the fixed name and port, plus a load balancer in front |

Data check: bed 2 set to Cleaning, then `docker compose down` and `up -d`: bed 2 is still Cleaning (volume kept the data).

## Notes

- PostgreSQL 18 images keep data under `/var/lib/postgresql`, so the volume is mounted there, not at `.../data`.
- The password is only in `.env`, which `.gitignore` and `.dockerignore` both exclude.
