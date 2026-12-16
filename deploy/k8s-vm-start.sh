#!/usr/bin/env bash
# Start minikube inside the VM. minikube's own downloader was very slow on our
# connection, so the Kubernetes preload is fetched with curl first, then checked.
set -euo pipefail
K8S=v1.37.0
F=preloaded-images-k8s-v18-$K8S-containerd-overlay2-amd64.tar.lz4
URL=https://storage.googleapis.com/minikube-preloaded-volume-tarballs/v18/$K8S/$F
DIR=~/.minikube/cache/preloaded-tarball
mkdir -p "$DIR"
if [ ! -f "$DIR/$F" ]; then
    echo "== downloading preload ($F)"
    # 8 parallel connections: a single connection gets throttled on our line
    command -v aria2c >/dev/null || sudo apt-get install -y -qq aria2 >/dev/null
    rm -f "$DIR/$F.part"
    aria2c -q -x 8 -s 8 -d "$DIR" -o "$F.part" "$URL"
    want=$(curl -sI "$URL" | tr -d '\r' | sed -n 's/^x-goog-hash: md5=//p' | base64 -d | xxd -p)
    have=$(md5sum "$DIR/$F.part" | cut -d' ' -f1)
    [ "$want" = "$have" ] || { echo "checksum mismatch"; exit 1; }
    mv "$DIR/$F.part" "$DIR/$F"
    echo "== preload ok (md5 $have)"
fi
minikube start --driver=docker --kubernetes-version=$K8S --cpus=2 --memory=2200
