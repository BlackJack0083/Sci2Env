"""Materialize one registered environment for internal hand-off."""

import argparse
import io
import json
import tempfile
from pathlib import Path
from zipfile import ZipFile

import pyarrow as pa
import pyarrow.parquet as pq

from . import execution
from .app import get_task, related
from .storage import assets, engine, events


def publish(task_id: str, destination: Path) -> Path:
    """Write an immutable directory with a Git-pinned environment and training index.

    Args:
        task_id: ID of a registered demo environment.
        destination: Parent directory of the environment snapshots.

    Returns:
        Directory containing the environment and both consumer indices.

    Raises:
        ValueError: The environment has not been registered.
    """
    with engine.connect() as db:
        task = get_task(db, task_id)
        if task["state"] != "released":
            raise ValueError("仅可生成已登记版本的快照")
        archive = execution.export_bytes(
            task, related(db, events, task_id), related(db, assets, task_id)
        )
    parent = destination / task_id
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / task["candidate"]["commit"]
    if target.is_dir():
        return target
    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        stage = Path(tmp) / "snapshot"
        with ZipFile(io.BytesIO(archive)) as bundle:
            bundle.extractall(stage)
        row = json.loads((stage / "jsonl/index.jsonl").read_text())
        row["split"] = "demo"
        schema = pa.schema(
            [
                ("environment_id", pa.string()),
                ("version", pa.string()),
                ("demo_only", pa.bool_()),
                ("lifecycle_status", pa.string()),
                ("workspace_path", pa.string()),
                ("instruction_path", pa.string()),
                ("verifier_path", pa.string()),
                ("image_digest", pa.string()),
                ("solver_local_image_id", pa.string()),
                ("verifier_local_image_id", pa.string()),
                ("evidence_path", pa.string()),
                ("split", pa.string()),
            ]
        )
        (stage / "training").mkdir()
        parquet = stage / "training/index.parquet"
        pq.write_table(pa.Table.from_pylist([row], schema=schema), parquet)
        manifest_path = stage / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        import hashlib

        manifest["files"]["training/index.parquet"] = hashlib.sha256(
            parquet.read_bytes()
        ).hexdigest()
        manifest_path.write_text(json.dumps(manifest, indent=2))
        try:
            stage.rename(target)
        except FileExistsError:
            pass
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    print(publish(args.task_id, args.destination))
