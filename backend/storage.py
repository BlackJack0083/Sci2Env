"""Persistence for the single-workspace demo."""

import os
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Column, Integer, MetaData, String, Table, Text, create_engine
from sqlalchemy.types import JSON

ROOT = Path(os.environ.get("SCIENCE_ENV_DATA", "var")).resolve()
ROOT.mkdir(exist_ok=True, parents=True)
engine = create_engine(
    f"sqlite:///{ROOT / 'workbench.db'}", connect_args={"timeout": 30}
)
schema = MetaData()
tasks = Table(
    "task",
    schema,
    Column("id", String, primary_key=True),
    Column("state", String, nullable=False),
    Column("version", Integer, nullable=False),
    Column("rev", Integer, nullable=False),
    Column("draft", JSON, nullable=False),
    Column("candidate", JSON),
    Column("runs", JSON),
    Column("votes", JSON),
)
events = Table(
    "event",
    schema,
    Column("id", Integer, primary_key=True),
    Column("task_id", String, nullable=False, index=True),
    Column("at", String),
    Column("actor", String),
    Column("action", String),
    Column("note", Text),
    Column("rev", Integer),
    Column("commit_id", String),
    Column("snapshot", JSON),
    Column("evidence", JSON),
)
assets = Table(
    "asset",
    schema,
    Column("id", String, primary_key=True),
    Column("task_id", String, index=True),
    Column("name", String),
    Column("kind", String),
    Column("digest", String),
    Column("size", Integer),
    Column("contract", JSON),
)
schema.create_all(engine)


@contextmanager
def write():
    """Serialize mutations so version checks and event writes are atomic."""
    with engine.connect() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
