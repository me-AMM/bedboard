#!/bin/bash
# bedboard-dos on|off|status
# Switches the whole Stage 4 DoS hardening, so the same attack can be run before and after.
#   on  : hardened Nginx site, nftables/sysctl limits, fail2ban web jails, 3 threaded pods with safe probes
#   off : the original baseline: plain Nginx site, no firewall limits, no web jails, 2 sync-worker pods
# Run it as the normal user (way1), not with sudo: it calls sudo itself where needed.
# While it is OFF the system is vulnerable on purpose. Switch it back on when the test is done.
# The sshd jail of fail2ban is not touched by this switch.
set -u
K=/home/way1/bedboard/k8s/hybrid
SA=/etc/nginx/sites-available
SE=/etc/nginx/sites-enabled/bedboard-stage4
JAILS="bedboard-flood bedboard-login"
[ "$(id -u)" -eq 0 ] && { echo "run as way1, not root"; exit 1; }

state(){
  local site net dep j up
  site=$(readlink "$SE" | grep -q baseline && echo baseline || echo hardened)
  net=$(systemctl is-active bedboard-dos-net.service 2>/dev/null)
  dep=$(kubectl -n bedboard get deploy bedboard -o jsonpath='{.spec.replicas} replicas, {.spec.template.spec.containers[0].args}' 2>/dev/null)
  up=""; for j in $JAILS; do sudo fail2ban-client status "$j" >/dev/null 2>&1 && up="$up $j"; done
  echo "nginx site : $site"
  echo "firewall   : $net (nftables table + SYN-flood settings)"
  echo "fail2ban   : ${up:- no web jails running}"
  case "$dep" in *gthread*) echo "pods       : hardened ($dep)" | cut -c1-70;; *) echo "pods       : baseline ($(echo "$dep" | cut -d, -f1), sync workers)";; esac
  curl -sk --max-time 5 https://127.0.0.1:1717/health; echo
}

restart_nginx(){ sudo nginx -t >/dev/null 2>&1 || { echo "nginx -t failed, not switching"; exit 1; }; sudo systemctl restart nginx; }

case "${1:-status}" in
  on)
    kubectl apply -f $K/app-hybrid.yaml >/dev/null && kubectl -n bedboard rollout status deploy/bedboard --timeout=300s
    sudo ln -sfn $SA/bedboard-stage4 "$SE"; restart_nginx
    sudo systemctl enable --now bedboard-dos-net.service
    sudo systemctl enable --now fail2ban; sudo fail2ban-client reload >/dev/null
    logger -t bedboard-dos "hardening ON by $USER"
    echo "Hardening is ON."; state ;;
  off)
    for j in $JAILS; do sudo fail2ban-client stop "$j" >/dev/null 2>&1; done
    sudo systemctl disable --now bedboard-dos-net.service
    sudo ln -sfn $SA/bedboard-stage4.baseline "$SE"; restart_nginx
    kubectl apply -f $K/app-hybrid.baseline.yaml >/dev/null
    kubectl -n bedboard delete pdb bedboard --ignore-not-found >/dev/null
    kubectl -n bedboard rollout status deploy/bedboard --timeout=300s
    logger -t bedboard-dos "hardening OFF by $USER"
    echo "Hardening is OFF: the system is vulnerable on purpose. Run: bedboard-dos on"; state ;;
  status) state
    echo; echo "firewall counters (packets dropped for too many new/open connections):"
    sudo nft list table inet bedboard_dos 2>/dev/null | grep -E 'counter packets' | sed 's/^[[:space:]]*//' | cut -c1-120 || true
    echo; echo "fail2ban bans (currently / total):"
    for j in $JAILS; do
      sudo fail2ban-client status "$j" 2>/dev/null | grep -E 'Currently banned|Total banned|Banned IP' | sed "s/^[^A-Z]*/$j: /"
    done ;;
  *) echo "usage: bedboard-dos on|off|status"; exit 2 ;;
esac
