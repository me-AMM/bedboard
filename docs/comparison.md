# Comparison of the four models (Table 7)

All measured on 16 Dec 2026 on one Ubuntu Server 26.04 VM (VMware, 8 vCPU, 6 GB RAM) on the team laptop. Details and scripts in the stage docs.

| Measure | VM | Containers | Kubernetes | Hybrid |
| --- | --- | --- | --- | --- |
| Time to start the service | App 0.45 s; full VM boot 16.7 s | 4.0 s (`compose up`); app restart 1.5 s | Fresh deploy 58 s; rolling restart 7.8 s | Rollout 8.1 s |
| Disk space used | App + venv 36 MB, DB data 42 MB (VM disk 5.6 GB) | Images 206 MB + 449 MB, volume 63 MB | Images 50 + 123 MB (compressed), PVC 63 MB, minikube base 1.89 GB | App image 50 MB, DB data on VM 42 MB |
| Memory used when idle | Gunicorn 134 MB, PostgreSQL 104 MB, Nginx 21 MB | app 74 MB, db 25 MB | app 79 MB x2, db 27 MB, cluster node ~1 GB | app 80 MB x2, PostgreSQL on VM 185 MB, cluster node ~1 GB |
| Behaviour when the app is stopped | Nginx 502 until manual start; systemd restarts crashes | No answer until manual start; Docker restarts crashes (0.5 s) | Deleted Pod replaced in 4.2 s, 0 failed requests | Same as Kubernetes; DB outage handled by readiness, back 2.3 s after DB returns |
| Effort to run four copies | Manual: more services or VMs + load balancer | Manual: 4 `docker run` or `--scale` + load balancer | One command | One command |

## Discussion

**Start-up and resources.** Containers were the quickest to bring up and the lightest to run: `docker compose up` reached a healthy service in 4.0 s, and the two containers used about 100 MB together when idle (app 74 MB, database 25 MB). On the VM, restarting the app process took only 0.45 s, but that assumes a VM that is already booted and installed by hand; a cold boot alone took 16.7 s. The VM's processes also showed more memory (Gunicorn 134 MB, PostgreSQL 104 MB), partly because `ps` counts PostgreSQL's shared memory once per process, so that figure overstates its real use.

**What Kubernetes costs and what it gives.** Kubernetes was the most expensive model: the minikube node used about 1 GB of RAM before our app did anything, its base image is 1.89 GB, and a fresh deploy took 58 s. In return it was the only model that kept the service running without a person: a deleted Pod was replaced in 4.2 s while 20 requests during the test all succeeded, four copies needed one command (3.8 s), and a restart rolled through the Pods with no downtime. On the VM and in plain containers a crash is restarted, but a stopped service stays down until someone starts it, and running four copies means extra services and a load balancer set up by hand.

**The hybrid.** Putting the app on Kubernetes and the database on the VM kept the self-healing and scaling where they help, on the stateless app, while the data stayed in one place that does not move when Pods are replaced. Deleting every app Pod lost no data, and when PostgreSQL was stopped, readiness probes took the Pods out of the Service instead of letting them return errors; the service came back 2.3 s after the database did, with no manual step. The price is more networking to configure (PostgreSQL on the host-only IP, ufw and `pg_hba.conf` limited to the cluster network, Nginx forwarding to the NodePort), and the single database is still a single point of failure.

**Limits of these measurements.** Each figure comes from one run on one laptop, with the cluster inside the same VM, so the models shared CPU and memory. Memory was read with different tools (`ps`, `docker stats`, `crictl stats`), and image sizes inside the cluster are compressed while Docker's are not, so small differences should not be over-read. The large differences, such as the cluster's 1 GB overhead and the gap between one-command and manual scaling, are clear despite this.

## Main conclusion

Containers start fastest and use the least memory. Kubernetes adds about 1 GB of cluster overhead, but it is the only model that repairs itself and scales with one command. The hybrid design keeps those strengths for the stateless app while the data stays on one stable VM.
