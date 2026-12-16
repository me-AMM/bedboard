# Stage 2 measurements (run from the project folder on the host):
#   powershell -ExecutionPolicy Bypass -File deploy\docker\measure.ps1
$ErrorActionPreference = "Continue"
$url = "http://localhost:8081"
function Wait-Healthy { $t0 = Get-Date; for ($i = 0; $i -lt 400; $i++) { try { if ((Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 "$url/health").StatusCode -eq 200) { return ((Get-Date) - $t0).TotalSeconds } } catch {}; Start-Sleep -Milliseconds 100 }; return -1 }
function Patch-Bed($id, $status) { Invoke-RestMethod -Method Patch -ContentType "application/json" -Body "{`"status`":`"$status`"}" "$url/api/beds/$id" }

"== Data survives a container restart (volume pgdata)"
$before = (Patch-Bed 2 "Cleaning").status
docker compose down 2>&1 | Out-Null          # removes both containers, keeps the volume
$t0 = Get-Date; docker compose up -d 2>&1 | Out-Null
$secs = Wait-Healthy
$after = ((Invoke-RestMethod "$url/api/beds?ward=Emergency") | ForEach-Object { $_ } | Where-Object { $_.id -eq 2 }).status
"bed 2 before: $before, after down/up: $after"
"warm start (compose up to healthy, images cached): {0:N1} s" -f ((Get-Date) - $t0).TotalSeconds
Patch-Bed 2 "Occupied" | Out-Null

"== App container restart only"
$t0 = Get-Date; docker restart app | Out-Null; Wait-Healthy | Out-Null
"app restart to healthy: {0:N1} s" -f ((Get-Date) - $t0).TotalSeconds

"== Disk"
docker image ls --format "{{.Repository}}:{{.Tag}} {{.Size}}" | Select-String "bedboard-app|postgres"
docker run --rm -v bedboard_pgdata:/v alpine du -sh /v 2>&1 | ForEach-Object { "volume pgdata: $_" }

"== Memory when idle (10 s after last request)"
Start-Sleep 10
docker stats --no-stream --format "{{.Name}} {{.MemUsage}} CPU {{.CPUPerc}}" app db

"== Behaviour when the app is stopped"
docker stop app | Out-Null
try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 "$url/health" | Out-Null; "still answering" } catch { "app stopped: no answer ($($_.Exception.Message.Split('.')[0]))" }
docker start app | Out-Null; Wait-Healthy | Out-Null

"== Crash test: kill the app's main process"
docker exec app python -c "import os, signal; os.kill(1, signal.SIGTERM)" 2>$null   # Gunicorn exits, Docker restarts it
Start-Sleep 1
$s = Wait-Healthy
"after killing PID 1: back in {0:N1} s (restart: unless-stopped), restarts so far: $(docker inspect -f '{{.RestartCount}}' app)" -f $s
