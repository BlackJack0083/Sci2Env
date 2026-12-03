#!/bin/bash
# node3 runs this once in every new sandbox, as root, before it uses Docker there.
#
# A template is built where the site's proxy settings are not known; a sandbox made from it has them in
# its environment. So here, with the settings of the sandbox this runs in:
#   - if the daemon was started without them, it is started again with them (it holds no images yet):
#     that is what lets it pull base images;
#   - the docker client is told to hand them to image builds and to containers (~/.docker/config.json),
#     with the bridge address added to the exceptions, so that the package index relay stays direct.
# Leaves `docker info` working, or exits 1 and says why.
set -u
http="${HTTP_PROXY:-${http_proxy:-}}"
https="${HTTPS_PROXY:-${https_proxy:-}}"
no="${NO_PROXY:-${no_proxy:-}}"
have() { tr '\0' '\n' < "/proc/$1/environ" 2>/dev/null | grep -qi '^https\?_proxy='; }
pid="$(pidof dockerd || true)"
if [ -n "$http$https" ]; then
  mkdir -p /root/.docker
  python3 - "$http" "$https" "${no:+$no,}172.17.0.1" > /root/.docker/config.json <<'PY'
import json, sys
names = ("httpProxy", "httpsProxy", "noProxy")
print(json.dumps({"proxies": {"default": {k: v for k, v in zip(names, sys.argv[1:]) if v}}}, indent=1))
PY
  if [ -n "$pid" ] && ! have "$pid"; then
    kill "$pid"
    for _ in $(seq 1 30); do pidof dockerd > /dev/null || break; sleep 0.5; done
    pid=""
  fi
fi
if [ -z "$pid" ]; then
  rm -f /var/run/docker.pid
  (setsid nohup dockerd >> /var/log/dockerd.log 2>&1 < /dev/null &)
fi
for _ in $(seq 1 60); do docker info > /dev/null 2>&1 && exit 0; sleep 0.5; done
echo "the Docker daemon did not come up:"; tail -5 /var/log/dockerd.log
exit 1
