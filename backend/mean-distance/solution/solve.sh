#!/bin/sh
set -eu
mkdir -p "${OUTPUT_DIR:-/logs/artifacts}"
python3 - "${INPUT_FILE:-/app/observations.jsonl}" "${OUTPUT_DIR:-/logs/artifacts}/mean.txt" <<'ENDPY'
import json,statistics,sys
from pathlib import Path
values=[json.loads(row)['value'] for row in Path(sys.argv[1]).read_text().splitlines()]
Path(sys.argv[2]).write_text(str(statistics.mean(values)))
ENDPY
