"""Training data for the future local fine-tunes: progress and export."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import select

from app.db.models import Job
from app.services import training_data

router = APIRouter(prefix="/api/training", tags=["training"])


def _jobs(request: Request) -> list[Job]:
    with request.app.state.db_session_factory() as session:
        jobs = list(session.scalars(select(Job).where(Job.user_fit_score.is_not(None))).all())
        session.expunge_all()
        return jobs


@router.get("/status")
def training_status(request: Request) -> dict[str, Any]:
    """How close you are: ~1000 field examples and ~400 grade examples."""
    return training_data.status(_jobs(request))


@router.api_route("/export", methods=["GET", "POST"])
def training_export(request: Request) -> dict[str, Any]:
    """Write backend/training_data/export/{fields,grades}_train.jsonl for the notebook."""
    profile_store = request.app.state.profile_store
    return training_data.export(_jobs(request), profile_store.to_llm_context())
