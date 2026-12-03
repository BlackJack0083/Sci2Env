#!/bin/bash
# Start command of the sandbox template for `node3 --sandbox e2b`: a Docker daemon whose images live
# in memory (the disk of a sandbox is small) and, if INDEX_UPSTREAM is set, a relay that gives image
# builds a package index. The template is snapshotted once this has run, so a sandbox made from it
# starts with the daemon already up. (ready.sh then gives the daemon the sandbox's proxy settings.)
mkdir -p /var/lib/docker
mountpoint -q /var/lib/docker || mount -t tmpfs -o "size=${DOCKER_STORE_SIZE:-70%}" tmpfs /var/lib/docker
dockerd > /var/log/dockerd.log 2>&1 &
for _ in $(seq 1 60); do docker info > /dev/null 2>&1 && break; sleep 1; done
if [ -n "${INDEX_UPSTREAM:-}" ]; then
  python3 /opt/node3/index_relay.py "$INDEX_UPSTREAM" 172.17.0.1 3141 > /var/log/index_relay.log 2>&1 &
fi
docker info > /dev/null 2>&1 && touch /run/node3-docker-ready
wait
