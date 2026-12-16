# Comparison of the four models (Table 7)

All measured on 16 Dec 2026 on one Ubuntu Server 26.04 VM (VMware, 8 vCPU, 6 GB RAM) on the team laptop. Details and scripts in the stage docs.

| Measure | VM | Containers | Kubernetes | Hybrid |
| --- | --- | --- | --- | --- |
| Time to start the service | App 0.45 s; full VM boot 16.7 s | 4.0 s (`compose up`); app restart 1.5 s | Fresh deploy 58 s; rolling restart 7.8 s | Rollout 8.1 s |
| Disk space used | App + venv 36 MB, DB data 42 MB (VM disk 5.6 GB) | Images 206 MB + 449 MB, volume 63 MB | Images 50 + 123 MB (compressed), PVC 63 MB, minikube base 1.89 GB | App image 50 MB, DB data on VM 42 MB |
| Memory used when idle | Gunicorn 134 MB, PostgreSQL 104 MB, Nginx 21 MB | app 74 MB, db 25 MB | app 79 MB x2, db 27 MB, cluster node ~1 GB | app 80 MB x2, PostgreSQL on VM 185 MB, cluster node ~1 GB |
| Behaviour when the app is stopped | Nginx 502 until manual start; systemd restarts crashes | No answer until manual start; Docker restarts crashes (0.5 s) | Deleted Pod replaced in 4.2 s, 0 failed requests | Same as Kubernetes; DB outage handled by readiness, back 2.3 s after DB returns |
| Effort to run four copies | Manual: more services or VMs + load balancer | Manual: 4 `docker run` or `--scale` + load balancer | One command | One command |

## Main conclusion

Containers start fastest and use the least memory. Kubernetes adds about 1 GB of cluster overhead, but it is the only model that repairs itself and scales with one command. The hybrid design keeps those strengths for the stateless app while the data stays on one stable VM.
