# Stage 1: Bed Board on a virtual machine

> **Current setup (since 21 Dec 2026, image 1.9.2):** this stage runs on the Stages 1-3 VM `bedboard-s123` at https://192.168.167.141:3443 (port 3080 redirects), set up by `deploy/vm/s123-setup.sh`. The rest of this page describes the first setup on 192.168.167.128; its measurements come from that VM.

> **Since image 1.5 this stage is HTTPS only:** open https://192.168.167.128 (the VMware forward on http://localhost:8080 now redirects there). Nginx terminates TLS with a self-signed certificate (`deploy/vm/tls-cert.sh`, `deploy/vm/https-install.sh`). The steps below describe the original HTTP setup.

The whole service (Flask app, Nginx, PostgreSQL) runs on one Ubuntu Server VM and opens in the host browser at http://localhost:8080.

## 1. Create the VM (VMware Workstation)

| Setting | Value |
| --- | --- |
| Guest OS | Ubuntu Server 26.04 LTS, no desktop, "Install OpenSSH server" ticked, no extra snaps |
| Resources | 8 vCPU, 6 GB RAM, 40 GB disk (Stage 1 alone fits in 2 vCPU and 2 GB; the extra room is for Docker and the minikube cluster in Stages 2 to 4) |
| Adapter 1 | NAT (VMnet8) |
| Adapter 2 | Host-only (used by Kubernetes in Stage 4) |
| User | `way1` |

After install, inside the VM:

```bash
sudo apt update && sudo apt upgrade -y
ip -br a   # ens33 = NAT IP, ens37 = host-only IP
```

Once the project is on the VM (step 4), give both adapters fixed addresses. With DHCP the NAT address can change at a reboot, which breaks the 8080 forward, and the host-only adapter only got an address from a fallback DHCP file:

```bash
sudo install -m 600 deploy/vm/netplan-static.yaml /etc/netplan/60-bedboard-static.yaml   # edit the addresses first
sudo netplan apply
```

Turn off the VMware Tools suspend and resume network scripts. On suspend they remove the IP address from every interface, Docker's bridges included, and on resume only ens33 and ens37 get theirs back, so minikube and the Stage 2 network stop working:

```bash
sudo vmware-toolbox-cmd script suspend disable
sudo vmware-toolbox-cmd script resume disable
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

Measured 16 Dec 2026 on the final VM (8 vCPU, 6 GB RAM), the same VM as Stages 2 to 4, with the other stages running. Memory is read from each systemd service's cgroup, the method `docker stats` uses, so it compares with the container figures. (A first run on a 2 vCPU, 2 GB VM used `ps` RSS, which also counts the containers' and Pods' processes on the same VM; those figures are replaced.)

| Measure | VM result |
| --- | --- |
| Time to start the service | App restart to first healthy answer: 0.45 s (median of 3 runs: 0.44, 0.45, 0.45; two earlier runs just after a reboot took 0.55 and 0.62 s). Full VM boot: 20.3 s |
| Disk space used | App + venv 36 MB, PostgreSQL data 64 MB (shared with Stage 4). Whole root disk 12 GB, but that now includes Docker and minikube |
| Memory used when idle | Gunicorn (`bedboard` service, 2 workers) 76 MB, PostgreSQL 61 MB, Nginx 9 MB (the same in all 3 runs, within 1 MB) |
| Behaviour when the app is stopped | Nginx returns 502 until someone runs `systemctl start bedboard`. A crash is restarted by systemd (`Restart=always`), a manual stop is not |
| Effort to run four copies | Manual: four more VMs, or four Gunicorn services on different ports plus Nginx load balancing. Not practical |

## Notes

- Ubuntu 26.04 ships PostgreSQL 18 (the proposal said 16). Containers use `postgres:18-alpine` so all models match.
- `bed_events` records every status change with its time (checked: 2 changes recorded by the API test).
