# Comparison of the four models (Table 7)

All measured on 16 Dec 2026 on one Ubuntu Server 26.04 VM (VMware, 8 vCPU, 6 GB RAM) on the team laptop, with image `bedboard-app:1.2`. Each time is the median of 3 runs of the scripts in `deploy/`, except where it says "one run". Details are in the stage docs.

| Measure | VM | Containers | Kubernetes | Hybrid |
| --- | --- | --- | --- | --- |
| Restart the app only | 0.45 s | 1.6 s | Rolling restart 5.6 s, 0 failed requests | Same as Kubernetes |
| Start the whole stack (everything installed and downloaded) | VM boot 20.3 s | `compose up` 4.2 s | Deploy 4.9 s | Switch to hybrid 8.1 s |
| First start, including downloads (one run) | Not measured (installed by `setup.sh`) | 103 s (build + pulls) | 58 s (pulls PostgreSQL) | As Kubernetes |
| Disk space used | App + venv 36 MB, DB data 64 MB | Images 206 + 449 MB on disk (50 + 123 MB compressed), volume 63 MB | Same images, 50 + 123 MB compressed; PVC 63 MB; minikube base image 1.89 GB | App image 50 MB compressed; DB data on the VM 64 MB; minikube base image 1.89 GB |
| Memory used when idle | Gunicorn 76 MB, PostgreSQL 61 MB, Nginx 9 MB | app 74 MB, db 25 MB | app 79 MB x2, db 25 MB; cluster node 0.9 to 1.6 GB | app 80 MB x2, PostgreSQL on the VM 61 MB; cluster node 0.9 to 1.6 GB |
| Behaviour when the app stops or crashes | Manual stop: Nginx 502 until someone starts it. Crash: systemd restarts it (down meanwhile) | Manual stop: no answer until started. Crash: Docker restarts it in 0.5 s (down meanwhile) | Deleted Pod replaced in 4.6 s, 0 of 200 requests failed. Scaled to 0: down | As Kubernetes. Database stopped: back 2.3 s after it returns. Database unreachable 40 s: 0 restarts, back 0.8 s after |
| Effort to run four copies | Manual: more services or VMs + load balancer | Manual: 4 `docker run`, or `--scale` after removing the fixed name and port, + load balancer | One command, 4 Pods ready in 2.0 s | One command, 4 Pods ready in 4.8 s |

## Discussion

**Start-up.** Which model is fastest depends on what is started. Restarting only the app is fastest on the VM (0.45 s), then in a container (1.6 s); a Kubernetes rolling restart takes 5.6 s because it starts a new Pod and waits for it to be ready before stopping an old one, but no request failed during it. Bringing up the whole stack, with everything already downloaded, is fastest with containers (4.2 s) and nearly as fast on Kubernetes (4.9 s); the VM has to boot (20.3 s). The first start with downloads took 103 s for containers (image build and pulls) and 58 s for Kubernetes (only the PostgreSQL pull, as the app image was built in Stage 2); these are single runs and not like for like.

**Resources.** Measured the same way (cgroups for the VM services and containers, `crictl` for Pods), the app uses about the same memory everywhere: 74 to 80 MB. PostgreSQL used 25 MB in a container and 61 MB as the VM's system service. Kubernetes adds its cluster node, 0.9 GB after a fresh start and 1.6 GB after the test runs, more than everything else together, plus a 1.89 GB base image.

**What Kubernetes costs and what it gives.** Restarting after a crash is not what sets Kubernetes apart: systemd on the VM and Docker's restart policy also do that, but with one copy the service is down until the process is back. What Kubernetes added was: two replicas behind a Service, so deleting a Pod caused no failed requests (0 of 200); it keeps the declared state, so a deleted Pod comes back, while a stopped service or container stays stopped; and scaling and rolling restarts take one command and kept serving (0 of 575 and 0 of 239 requests failed). That needed a 5 s `preStop` pause; before it, a request could fail when a Pod was deleted or scaled down. Its limit here: the cluster has one node inside the same VM, so if the node or the VM fails, everything stops.

**The hybrid.** Putting the app on Kubernetes and the database on the VM kept the self-healing and scaling where they help, on the stateless app, while the data stayed in one place that does not move when Pods are replaced and is backed up every night. Deleting every app Pod lost no data. When PostgreSQL was stopped, readiness probes took the Pods out of the Service, and the service came back 2.3 s after the database did, with no manual step. When the database was unreachable for 40 s, the Pods were taken out of the Service but not restarted, because liveness uses `/livez`, which never touches the database. The price is more networking to configure (PostgreSQL reachable on the host-only IP, ufw and `pg_hba.conf` limited to the cluster network, Nginx forwarding to the NodePort), and the single database is still a single point of failure.

**Limits of these measurements.** Each time is the median of 3 runs on one laptop, with the cluster inside the same VM, so the models shared CPU and memory; the first-start times are single runs. The cluster node's memory depends on recent activity, which is why it is given as a range. Small differences should not be over-read; the large ones (the cluster's overhead, one-command against manual scaling, no failed requests with two replicas) are clear.

## Main conclusion

To restart one process the VM is fastest, and to bring up the whole stack containers are fastest; both are light. Kubernetes costs a cluster node of about 1 to 1.6 GB and restarts more slowly, but with two replicas no request failed when Pods were deleted, scaled or restarted, and it scales with one command. The hybrid keeps those strengths for the stateless app, while the data stays in one place on the VM.
