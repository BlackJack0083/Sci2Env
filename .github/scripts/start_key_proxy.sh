#!/usr/bin/env bash
set -euo pipefail

[[ -n "$KEY_PROXY_OPENAI_API_KEY$KEY_PROXY_ANTHROPIC_API_KEY" ]] || { echo "::error::Missing model gateway credential"; exit 1; }
token=$(openssl rand -hex 24)
echo "::add-mask::$token"
host=$(ip -4 -o addr show docker0 | awk '{print $4}' | cut -d/ -f1)
KEY_PROXY_TOKEN="$token" nohup python3 base/.github/scripts/key_proxy.py \
  --bind "$host" --port 8787 --log "$RUNNER_TEMP/proxy.log" > "$RUNNER_TEMP/proxy.out" 2>&1 &
curl --fail --silent --retry 8 --retry-connrefused "http://$host:8787/healthz" > /dev/null
echo "url=http://$host:8787" >> "$GITHUB_OUTPUT"
echo "token=$token" >> "$GITHUB_OUTPUT"
