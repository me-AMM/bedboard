# Stage 1: Bed Board on a virtual machine

The whole service (Flask app, Nginx, PostgreSQL) runs on one Ubuntu Server VM and opens in the host browser at http://localhost:8080.

## 1. Create the VM (VMware Workstation)

| Setting | Value |
| --- | --- |
| Guest OS | Ubuntu Server 26.04 LTS, no desktop, "Install OpenSSH server" ticked, no extra snaps |
| Resources | 2 vCPU, 2 GB RAM, 20 GB disk |
| Adapter 1 | NAT (VMnet8) |
| Adapter 2 | Host-only (used by Kubernetes in Stage 4) |
| User | `way1` |

After install, inside the VM:

```bash
sudo apt update && sudo apt upgrade -y
ip -br a   # ens33 = NAT IP, ens37 = host-only IP
```

## 2. Open the app in the host browser

VMware: Edit > Virtual Network Editor > VMnet8 > NAT Settings > Add:
host port 8080 -> VM NAT IP, port 80.

## 3. SSH key from the host (PowerShell)

```powershell
ssh-keygen -t ed25519
type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh way1@<host-only IP> "mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
```

If SSH says "Bad owner or permissions" on `.ssh\config`, remove other users' access:
`icacls "$env:USERPROFILE\.ssh\config" /inheritance:r /grant:r "$env:USERNAME:F" "SYSTEM:F" "Administrators:F"`

## 4. Copy the project and run the setup script

```powershell
scp -r bedboard way1@<host-only IP>:/home/way1/
ssh way1@<host-only IP> "cd ~/bedboard && bash deploy/vm/setup.sh"
```

`deploy/vm/setup.sh` does, in order (safe to run again):

1. Installs Nginx, PostgreSQL, Python, ufw.
2. Creates `.env` with a random database password (mode 600, never committed).
3. Creates the `bedboard` database and user.
4. Creates a Python venv, installs Flask, Gunicorn and psycopg, loads 5 wards and 60 synthetic beds.
5. Runs Gunicorn on 127.0.0.1:5000 as the `bedboard` systemd service (restarts on crash).
6. Puts Nginx on port 80 as a reverse proxy to the app.
7. Turns on ufw, allowing only ports 22 and 80.
8. Checks `/health`.

Open http://localhost:8080 on the host.

## 5. Measurements (run `bash deploy/vm/measure.sh` on the VM)

Measured 16 Dec 2026 on VMware Workstation, 2 vCPU, ~1.6 GB usable RAM.

| Measure | VM result |
| --- | --- |
| Time to start the service | App restart to first healthy answer: 0.45 s. Full VM boot: 16.7 s |
| Disk space used | App + venv 36 MB, PostgreSQL data 42 MB, whole VM root disk 5.6 GB |
| Memory used when idle | VM total 645 MB; Gunicorn (2 workers) 134 MB, PostgreSQL 104 MB, Nginx 21 MB |
| Behaviour when the app is stopped | Nginx returns 502 until someone runs `systemctl start bedboard`. A crash is restarted by systemd (`Restart=always`), a manual stop is not |
| Effort to run four copies | Manual: four more VMs, or four Gunicorn services on different ports plus Nginx load balancing. Not practical |

## Notes

- Ubuntu 26.04 ships PostgreSQL 18 (the proposal said 16). Containers use `postgres:18-alpine` so all models match.
- `bed_events` records every status change with its time (checked: 2 changes recorded by the API test).
