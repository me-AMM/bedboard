# Bed Board: One Service, Four Ways

CET322 Introduction to Cloud Computing course project, Track C (Healthcare).
A small hospital bed availability service (Flask + PostgreSQL), deployed on a VM, in containers, on Kubernetes and as a hybrid.
Synthetic data only: no real patient information.

## What it does

- Shows every ward's beds as Free, Occupied or Cleaning, with free-bed counts, occupancy % and an "Almost full" / "Full" warning per ward (20% free or less / none free). Open pages check for changes every 5 seconds and update in place only when the board changed (30-second reload without JavaScript).
- Filter by ward and status, or search by bed label (for example `ICU-03`).
- A bed moves one step round the cycle Free -> Occupied -> Cleaning -> Free and nothing else.
- Every change is recorded with its time (`bed_events`) and can be read on the bed's History page (`/beds/<id>/history`) or on `/history` (recent changes, whole hospital).
- Each bed has a `version` that goes up with every change. If someone else changed the bed after you loaded the page, your save is refused (a notice on the page, `409` from the API) instead of overwriting their change.
- JSON API: `GET /api/beds?ward=&status=&q=`, `GET /api/summary`, `GET /api/history?limit=`, `GET /api/beds/<id>/history?limit=`, `PATCH /api/beds/<id>` with `{"status": "Occupied", "version": 3}` (`version` is optional; a wrong move gives `400`, a stale `version` gives `409`).
- Everyone logs in first (see "Login and roles" below), over HTTPS. Every change records who made it, shown in the History pages.
- Each bed shows how long it has been in its status. A bed that has been Cleaning for 60 minutes or more (`CLEAN_WARN_MINUTES`) is highlighted, and its ward card says how many.
- Admins add wards and beds, retire and restore beds, and delete a bed or ward that has no history (page `/admin/beds`). Only a Free bed can be retired; a retired bed is off the board and the counts but keeps its history.
- The app keeps a small pool of database connections per worker (`DB_POOL_MAX`, default 4) instead of opening one for every query; `/metrics` shows the pool.
- Tests: `tests/test_bedboard.py`, `tests/test_stage4.py` and `tests/test_demo.py`, 209 in total (need a PostgreSQL database whose name ends in `_test`; see the top of the files).
- `/health` (checks the database; used for readiness), `/livez` (never touches the database; used for liveness) and `/metrics` (Prometheus text format).

## Web interface (images 1.7 to 1.9.2)

- One shared layout for every page: header and navigation, messages, footer. Light and dark theme (follows the device, or the toggle; the choice is kept in the `bb_theme` cookie and applied by the server, so the page never flashes).
- Status colours with an icon and a label everywhere (Free, Occupied, Cleaning), readable contrast, visible keyboard focus. Works on a phone: no sideways scrolling at 375 px; tables turn into cards.
- Dashboard (`/`): summary cards, "Almost full" wards and "Cleaning too long" beds, occupancy per ward as stacked bars (inline SVG), then one filter bar (ward + status + search) whose values stay in the URL, so a filtered view can be bookmarked and shared.
- Bed page (`/beds/<id>`): state, the next step in the cycle (staff and admin), the full timeline from `bed_events` (old -> new status, who, when, how long each status lasted), 20 changes per page, and the time spent in each status over the last 7 days. `/history` pages with `?page=`.
- Near-live updates without long-lived connections: pages poll `GET /api/board/version` every 5 s with `If-None-Match`, so an unchanged board costs a `304` with no body. On a change the page fetches itself and swaps its content in place: no reload, the scroll position stays, and nothing changes while you are typing. "Mark ..." buttons save the same way. Polling pauses while the tab is hidden, backs off when the server is busy, and a tab that was signed out (for example by a login as another user in another tab) follows the new login by itself. No SSE or WebSockets (each would hold one of the 4 gunicorn threads per Pod).
- Changes are easy to spot: changed beds glow for a few seconds and a toast says what changed ("ICU-03 is now Cleaning").
- Ward screen (`/screen`): every active bed as a big coloured tile, grouped by ward, with a clock and a full-screen button: a nurses' station or TV display that updates itself. Read-only for every role.
- Full-ward alert: when a ward runs out of free beds a red toast appears; with alerts switched on (bell button) there is also a sound and a browser notification.
- Times are shown in the hospital's time zone (`APP_TIMEZONE`, default `Africa/Cairo`); the database answers in UTC. The footer says which clock the page uses.
- Risky admin actions (disable a user, reset a password, retire or remove a bed, delete a ward) go through a confirmation page first. The server still checks everything; the pages work without JavaScript.
- Friendly 403/404/405/500 pages that never touch the database, and empty states. When the database is down the app answers `503` with a "The database is unavailable" page that retries itself (the API returns `{"error": "database unavailable"}`), and an open board shows a red banner and greys out. When no Pod answers at all, Nginx serves a designed `503` page (`deploy/vm/bb-unavailable.html`).
- No CDNs, web fonts or frameworks: one CSS file and one small JS file from `static/`. A Content-Security-Policy header allows only the app's own scripts and styles (no inline scripts or handlers). Jinja autoescaping stays on.
- Stage 4 readiness uses `/livez`, so during a database outage the Pods keep serving that page instead of being taken out of the Service.

Screenshots (synthetic demo data):

| Dashboard (admin, light) | Dashboard (viewer, dark) |
| --- | --- |
| ![Dashboard, light theme](docs/screenshots/stage4-ui-dashboard-light.png) | ![Dashboard, dark theme, read-only viewer](docs/screenshots/stage4-ui-dashboard-dark-viewer.png) |
| **Bed page (staff)** | **Database unavailable** |
| ![Bed page with timeline](docs/screenshots/stage4-ui-bed-page.png) | ![Database unavailable page](docs/screenshots/stage4-ui-database-unavailable.png) |
| **Ward screen (TV mode) after a change** | **Board: changed row and toast** |
| ![Ward screen with a full ward, change toasts and alert](docs/screenshots/stage4-ui-ward-screen.png) | ![Board with a highlighted changed row](docs/screenshots/stage4-ui-live-highlight.png) |

Phone width (375 px): board, bed list, confirmation step and 404 page.

![Phone views](docs/screenshots/stage4-ui-phone.png)

## Login and roles

| Role | Can do |
| --- | --- |
| `viewer` | Read the beds, the history and the JSON read APIs |
| `staff` | Everything a viewer can, plus change a bed's status |
| `admin` | Everything staff can, plus the Users page (add users, reset passwords, change roles, disable accounts) and the Beds & wards page |

- All four stages are HTTPS only. Nginx on the VM terminates TLS with one self-signed certificate (`deploy/vm/tls-cert.sh`, `deploy/vm/https-install.sh`), so the browser shows a certificate warning once per address. The old HTTP ports only redirect; the API answers `426` over HTTP because a Basic login sent there would already be unencrypted. `COOKIE_SECURE=1` keeps the session cookie off plain HTTP.
- Pages use a login form and a signed session cookie (8 hours). The JSON API accepts HTTP Basic (`curl -u name:password ...`) as well; Basic is accepted on `/api/` only. A browser session must send its security token (`csrf_token` form field or `X-CSRF-Token` header) on every change; Basic callers do not need one.
- Five wrong passwords in a row from one client address lock that account for that address for 60 seconds; other addresses can still log in. The login error never says whether the username or the password was wrong.
- `/health`, `/livez` and `/metrics` need no login and never touch the user table, so the probes and Prometheus keep working.
- `SECRET_KEY` (32+ characters, the same on every copy of the app) must be set or the app will not start. Each stage uses its own cookie name (`SESSION_COOKIE_NAME`) because browsers share cookies across ports of one host.
- The first start of an empty `users` table creates `admin`, `staff` and `viewer` from `ADMIN_PASSWORD`, `STAFF_PASSWORD` and `VIEWER_PASSWORD` in `.env`. After that the passwords live in the database (hashed with scrypt); change them on the account page or the Users page. Changing `.env` later does not change them.
- Lost the only admin password? Run `DELETE FROM users;` in the database and restart the app: the three accounts are created again from `.env`.
- The demo passwords are for a lab network only. Short or simple passwords are weak even with the lockout; change them before showing the app to anyone else.

## Where each model runs (Stages 1-3 on their own VM, 192.168.167.141; Stage 4 on two VMs)

Since 21 Dec 2026 Stages 1-3 run image 1.9.2 on a clone of the Stage 4 app VM (`bedboard-s123`, host-only IP 192.168.167.141, NAT 192.168.96.141), each stage with its own database and none of them touching the Stage 4 database VM. One script sets up all three: `deploy/vm/s123-setup.sh` (undo: `deploy/vm/s123-undo.sh`). The stage guides below still describe the first setup on 192.168.167.128 with ports 443/8444/8445, and their measurements come from that VM.

| Model | Open from the host (HTTPS) | Guide |
| --- | --- | --- |
| 1. VM (Nginx + Gunicorn + PostgreSQL) | https://192.168.167.141:3443 (port 3080 redirects) | `docs/stage1-vm.md` |
| 2. Containers (Docker Compose) | https://192.168.167.141:3444 (port 3081 redirects) | `docs/stage2-containers.md` |
| 3. Kubernetes (minikube) | https://192.168.167.141:3445 (port 3082 redirects) | `docs/stage3-kubernetes.md` |
| 4. Hybrid (app on Kubernetes, DB on its own VM) | https://192.168.167.140:1717 (app VM; database VM 192.168.167.150, PostgreSQL 18 over TLS) | `docs/stage4-hybrid.md` |

The app containers and Pods themselves speak plain HTTP; Nginx on the VM is the HTTPS front for all four stages (for Stage 2 that means the VM's Nginx sits in front of the container, reached on 127.0.0.1:5081). Undo: `deploy/vm/https-undo.sh`.

Stage 4 first shared Stage 3's cluster on the original VM (192.168.167.128, port 8445). It now runs on its own app VM (Nginx HTTPS on 192.168.167.140:1717 in front of minikube, 3 Pods) with the database on a separate VM (192.168.167.150, PostgreSQL 18 over TLS). `docs/stage4-hybrid.md` describes the first setup and its measurements. The four-way comparison is in `docs/comparison.md`.

## Layout

| Path | Purpose |
| --- | --- |
| `app.py`, `seed.py`, `templates/`, `static/` | The app, seed data (5 wards, 60 beds), pages, CSS/JS/icon |
| `tests/` | Unit tests (209) |
| `Dockerfile`, `docker-entrypoint.sh`, `compose.yaml` | Stage 2 image and containers |
| `k8s/` | Stage 3 manifests; `k8s/hybrid/` for Stage 4 |
| `deploy/vm/` | VM setup (Stage 1 alone: `setup.sh`; Stages 1-3 on the clone: `s123-setup.sh`), systemd units, Nginx configs, fixed IPs, minikube start at boot, Stage 4 database access, nightly backups and restore test, Stage 4 DoS hardening (Nginx limits, nftables, fail2ban, `bedboard-dos` switch) and the Nginx 503 page |
| `deploy/docker/`, `deploy/k8s/` | Test and measurement scripts |
| `.env.example` | Settings template; copy to `.env` (never committed) |

## Status

- [x] Stage 1: virtual machine
- [x] Stage 2: containers
- [x] Stage 3: Kubernetes
- [x] Stage 4: hybrid
