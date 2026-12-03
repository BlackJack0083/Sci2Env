#!/usr/bin/env bash
# Run in the trusted outer Sysbox. The reviewed files are inputs to Harbor's judge.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
source /dev/shm/scienv-review/model.env
rm /dev/shm/scienv-review/model.env
finish() {
  rc=$?
  trap - EXIT
  printf '{"stage":"%s","exit_code":%d}\n' "$stage" "$rc" > complete.json
  curl -fsS --retry 3 -T complete.json "$COMPLETE_URL" >/dev/null
  exit "$rc"
}
stage=setup
trap finish EXIT
if ! docker info >/dev/null 2>&1; then
  dockerd >docker.log 2>&1 &
  for i in {1..45}; do docker info >/dev/null 2>&1 && break; sleep 1; done
fi
export PATH="/root/.local/bin:$PATH"
if [[ "${BOOTSTRAP:-0}" == 1 ]]; then
  bash bootstrap.sh
fi
docker compose version
harbor --version
stage=input
curl -fsS --retry 3 -o task.tar.gz "$INPUT_URL"
mkdir task && tar -xzf task.tar.gz -C task
stage=judge
# Terminus calls the model from the outer controller. No model key is passed via --ae.
export OPENAI_API_KEY
set +e
timeout "$JUDGE_TIMEOUT" harbor check task -a terminus-2 -m "$MODEL" -e docker \
  --ak "api_base=$MODEL_URL" --ak "max_turns=$MAX_TURNS" \
  --ak 'model_info={"max_input_tokens":65536,"max_output_tokens":8192,"input_cost_per_token":0,"output_cost_per_token":0}' \
  -r rubric.toml -o jobs --job-name review >harbor.log 2>&1
rc=$?
set -e
if [[ -f jobs/review/check_report.json ]]; then
  stage=upload
  curl -fsS --retry 3 -T jobs/review/check_report.json "$REPORT_URL" >/dev/null
fi
stage=judge
exit "$rc"
