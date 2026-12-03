#!/usr/bin/env bash
# For a disposable lab smoke test on ml-base. Prepared worker images skip this step.
set -euo pipefail
if ! docker compose version >/dev/null 2>&1; then
  mkdir -p /root/.docker/cli-plugins
  curl -fsSL --retry 2 -o compose https://github.com/docker/compose/releases/download/v2.39.4/docker-compose-linux-x86_64
  echo '7af95166a730b87e172d4fc9aefea8725d3c6c7327d59149267b452114ddb7d4  compose' | sha256sum -c -
  install -m755 compose /root/.docker/cli-plugins/docker-compose
fi
if ! command -v harbor >/dev/null; then
  python3 -m pip install -q --target /tmp/scienv-uv uv
  /tmp/scienv-uv/bin/uv tool install --python 3.12 'harbor==0.27.0'
fi
