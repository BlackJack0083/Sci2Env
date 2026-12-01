#!/bin/sh
set -eu
mkdir -p "${VERIFIER_DIR:-/logs/verifier}"
python3 - "${ARTIFACT_DIR:-/logs/artifacts}/mean.txt" "${VERIFIER_DIR:-/logs/verifier}/reward.txt" <<'ENDPY'
from pathlib import Path
import sys,math
try:
    actual=float(Path(sys.argv[1]).read_text())
    ok=math.isclose(actual,3,abs_tol=1e-8,rel_tol=0)
except (FileNotFoundError, ValueError):
    ok=False
Path(sys.argv[2]).write_text('1' if ok else '0')
ENDPY
