"""Check the NVIDIA devices that Docker can actually expose to Harbor."""

import csv
import re
import subprocess
import sys
from pathlib import Path


def check_devices(config, devices):
    for phase, env in (("solver", config.get("environment", {})),
                       ("verifier", config.get("verifier", {}).get("environment", {}))):
        count = env.get("gpus") or 0
        if len(devices) < count:
            raise ValueError(f"{phase} requests {count} GPUs; Docker sees {len(devices)}")
        types = env.get("gpu_types") or []
        # Harbor Docker selects GPUs by count. Every selectable card must match.
        if count and types and "any" not in (model.lower() for model in types):
            allowed = [set(re.findall(r"[A-Z0-9]+", model.upper())) for model in types]
            for name in devices:
                # A100-80GB also matches NVIDIA A100-SXM4-80GB, but L4
                # must not match L40. Match whole model and capacity tokens.
                tokens = set(re.findall(r"[A-Z0-9]+", name.upper()))
                if not any(model and model <= tokens for model in allowed):
                    raise ValueError(f"{phase} accepts {types}, but this runner exposes {name}")


if __name__ == "__main__":
    import tomllib

    with Path(sys.argv[1]).open("rb") as stream:
        config = tomllib.load(stream)
    output = subprocess.check_output([
        "docker", "run", "--rm", "--gpus", "all", "ubuntu:22.04",
        "nvidia-smi", "--query-gpu=name", "--format=csv,noheader",
    ], text=True)
    devices = [row[0].strip() for row in csv.reader(output.splitlines()) if row]
    check_devices(config, devices)
    print("Docker GPU devices:", ", ".join(devices))
