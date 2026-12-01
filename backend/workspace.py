"""Read models for the project workbench and its asset catalog."""

from fastapi import APIRouter
from sqlalchemy import func, select

from .storage import assets, engine, events, tasks

router = APIRouter(prefix="/api")


@router.get("/workspace")
def workspace():
    """Return task summaries and recent activity without loading proposal bodies."""
    last = (
        select(events.c.task_id, func.max(events.c.id).label("id"))
        .group_by(events.c.task_id)
        .subquery()
    )
    summaries = (
        select(
            tasks.c.id,
            tasks.c.draft["title"].as_string().label("title"),
            tasks.c.draft["domain"].as_string().label("domain"),
            tasks.c.draft["resources"].as_string().label("resources"),
            tasks.c.state,
            tasks.c.rev,
            tasks.c.candidate["commit"].as_string().label("commit"),
            tasks.c.votes,
            events.c.actor,
            events.c.at,
        )
        .select_from(
            tasks.outerjoin(last, last.c.task_id == tasks.c.id).outerjoin(
                events, events.c.id == last.c.id
            )
        )
        .order_by(events.c.id.desc())
    )
    activity = (
        select(
            events.c.id,
            events.c.task_id,
            events.c.actor,
            events.c.action,
            events.c.rev,
            events.c.at,
        )
        .order_by(events.c.id.desc())
        .limit(48)
    )
    with engine.connect() as db:
        return {
            "tasks": db.execute(summaries).mappings().all(),
            "activity": db.execute(activity).mappings().all(),
        }


@router.get("/assets")
def catalog():
    """List actual submitted materials, including their originating task."""
    with engine.connect() as db:
        return (
            db.execute(select(assets).order_by(assets.c.name, assets.c.id))
            .mappings()
            .all()
        )
