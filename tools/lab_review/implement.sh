#!/usr/bin/env bash
# Runs in an H Sysbox. The controller supplies the platform code separately
# from the pinned task. Only the controller can push to the MR.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
source /dev/shm/scienv-review/model.env
rm /dev/shm/scienv-review/model.env
stage=setup
finish() {
  rc=$?
  trap - EXIT
  if [[ "$rc" == 0 && "$stage" != implemented && "$stage" != validated ]]; then rc=1; fi
  printf '{"stage":"%s","exit_code":%d}\n' "$stage" "$rc" > complete.json
  curl -fsS --retry 3 -T complete.json "$COMPLETE_URL" >/dev/null
  exit "$rc"
}
trap finish EXIT
trap 'exit 143' TERM HUP
trap 'exit 130' INT
if ! docker info >/dev/null 2>&1; then
  dockerd >docker.log 2>&1 &
  for i in {1..45}; do docker info >/dev/null 2>&1 && break; sleep 1; done
  docker info >/dev/null
fi
# The parent directory is private. Reproduce normal checkout permissions for
# files that will be copied into solver and verifier images.
umask 022
mkdir -p "input/$TASK" platform
curl -fsS --retry 3 "$PLATFORM_URL" | tar -xz -C platform
curl -fsS --retry 3 "$INPUT_URL" | tar -xz -C "input/$TASK"
base="$PWD"
if [[ "$PHASE" == implement ]]; then
  stage=implement
  git -C input init -q
  git -C input add -f -- "$TASK"
  git -C input -c user.name=Sci2Env -c user.email=ci@localhost commit -qm input
  export NODE3_PIP_INDEX_URL NODE3_PIP_TRUSTED_HOST
  export SCI2ENV_MODEL SCI2ENV_MODEL_KEY SCI2ENV_MODEL_URL SCI2ENV_MODEL_REVISION
  rc=0
  PYTHONPATH="$base/platform/implement/src" python -m node3 implement "$base/input/$TASK" \
    --profile sci2env --reviewed-markdown --sandbox docker --out "$base/output" || rc=$?
  report="output/runs/${TASK##*/}/run.json"
  if [[ -f "$report" ]]; then
    python - "$report" <<'PY' > report.json
import json, sys
with open(sys.argv[1]) as file:
    report = json.load(file)
fields = ("task", "profile", "sandbox", "verdict", "written_back")
summary = {key: report[key] for key in fields}
for key, fields in (("gates", ("gate", "status", "mode")), ("stages", ("stage", "status")),
                    ("tickets", ("audience", "title", "question"))):
    summary[key] = [{field: row[field] for field in fields} for row in report[key]]
print(json.dumps(summary))
PY
    curl -fsS --retry 3 -T report.json "$REPORT_URL" >/dev/null
  fi
  if [[ "$rc" == 0 ]]; then
    git -C input add -f -A -- "$TASK"
    git -C input diff --cached --binary --no-ext-diff --no-textconv --no-renames HEAD -- "$TASK" >runtime.patch
    curl -fsS --retry 3 -T runtime.patch "$PATCH_URL" >/dev/null
    stage=implemented
  fi
  exit "$rc"
fi

# Validate the tree independently after publication, including the actual
# Harbor reward in each trial. Stop at the first failing check.
cd input
export PYTHONSAFEPATH=1
stage=required-files
for file in task.toml instruction.md environment/Dockerfile tests/Dockerfile tests/test.sh solution/solve.sh; do
  test -f "$TASK/$file"
done
for check in "$base"/platform/ci_checks/check-*.sh; do
  stage=$(basename "$check" .sh)
  bash "$check" "$TASK"
done
stage=backend
python - "$TASK/task.toml" <<'PY'
import sys, tomllib
with open(sys.argv[1], "rb") as file:
    task = tomllib.load(file)
for env in (task.get("environment", {}), task.get("verifier", {}).get("environment", {})):
    if ((env.get("backend") or env.get("validate_env") or "docker") != "docker"
            or any(env.get(k) for k in ("gpus", "tpu", "tpus"))):
        sys.exit("This CPU Sysbox cannot validate the requested backend.")
PY
stage=similarity
if [[ -n "${NODE3_PIP_INDEX_URL:-}" ]]; then
  export UV_DEFAULT_INDEX="$NODE3_PIP_INDEX_URL"
fi
if [[ -n "${NODE3_PIP_TRUSTED_HOST:-}" ]]; then
  export UV_INSECURE_HOST="$NODE3_PIP_TRUSTED_HOST"
fi
uv run --no-project --with scikit-learn==1.6.1 python "$base/platform/ci_checks/check-similarity.py" "$TASK" "$base/platform/tasks"
for ctx in environment tests; do
  stage=build-$ctx
  python "$base/platform/.github/scripts/retry_docker_build.py" --tag "scienv-validate-$ctx" --context "$TASK/$ctx"
done
for agent in oracle nop; do
  stage=$agent
  harbor run -p "$TASK" --agent "$agent" --env docker --force-build -o trials --job-name "$agent"
  python - "$agent" <<'PY'
import json, sys
from pathlib import Path
agent = sys.argv[1]
result, = (Path("trials") / agent).glob("*/result.json")
trial = json.loads(result.read_bytes())
if trial.get("exception_info") is not None or trial["verifier_result"]["rewards"]["reward"] != int(agent == "oracle"):
    sys.exit(f"{agent} returned an unexpected result")
PY
done
stage=validated
