from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.services.auto_apply.choice_answers import home_area, location_rank
from app.services import training_data
from app.db.models import Job, JobStatus
from app.services.ats_detector import detect_ats
from app.services.career_ops_bridge import CareerOpsBridge
from app.services.daemon.worker import apply_gatekeeper_result
from app.services.gatekeeper import LOW_FIT_REJECT_BELOW, Gatekeeper
from app.services.profile_store import ProfileStore
from app.services.url_utils import _canonicalize_url, unwrap_and_canonicalize

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

_HTML_TAG_RE = re.compile(r"<[^>]+>")


class StageUrlRequest(BaseModel):
    """Payload for manually staging and Gatekeeper-scoring a job URL."""

    url: str = Field(min_length=1)
    title: str | None = None
    company: str | None = None
    location: str | None = None
    jd_text: str | None = None
    source: str = "manual"
    promote_to_ready: bool = False


class JobUpdateRequest(BaseModel):
    """Payload for updating job status, drafted answers, resume path, or notes."""

    status: JobStatus | None = None
    drafted_answers: list[dict[str, Any]] | None = None
    resume_path: str | None = None
    notes: str | None = None
    title: str | None = None
    company: str | None = None
    location: str | None = None
    user_fit_score: int | None = Field(default=None, ge=0, le=100)
    user_grade_note: str | None = None
    clear_user_grade: bool = False


# Statuses you can throw out by hand (anything not yet submitted or mid-fill).
_USER_REJECTABLE = {
    JobStatus.SCOUTED.value,
    JobStatus.READY_FOR_REVIEW.value,
    JobStatus.NEEDS_HUMAN_AUTH.value,
    JobStatus.AWAITING_SUBMIT.value,
    JobStatus.SKIPPED.value,
}
# Saving your own grade below this rejects the job for you.
USER_GRADE_REJECT_BELOW = LOW_FIT_REJECT_BELOW


def reject_by_user(job: Job, reason: str) -> bool:
    """Explicit human "not for me": straight to REJECTED. False if it can't be."""
    if job.status not in _USER_REJECTABLE:
        return False
    job.status = JobStatus.REJECTED.value
    job.dealbreaker_reason = reason[:500]
    return True


def _user_grade_reason(job: Job) -> str:
    note = f": {job.user_grade_note}" if job.user_grade_note else ""
    return f"You graded it {job.user_fit_score}/100{note}"


class RejectRequest(BaseModel):
    reason: str | None = None


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


def serialize_job(job: Job, *, deduplicated: bool | None = None) -> dict[str, Any]:
    """Serialize a Job ORM row with parsed Gatekeeper analysis and drafted answers."""
    fit_analysis = _safe_json_loads(job.fit_analysis_json, {})
    if not isinstance(fit_analysis, dict):
        fit_analysis = {}
    drafted_answers = _safe_json_loads(job.drafted_answers_json, [])
    if not isinstance(drafted_answers, list):
        drafted_answers = []

    payload: dict[str, Any] = {
        "id": job.id,
        "url": job.url,
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "source": job.source,
        "ats_type": job.ats_type,
        "description": job.description,
        "status": job.status,
        "fit_score": job.fit_score,
        "career_ops_tier": job.career_ops_tier,
        "dealbreaker_reason": job.dealbreaker_reason,
        "term_months": fit_analysis.get("term_months"),
        "term_unknown": bool(fit_analysis.get("term_unknown", False)),
        "rubric": fit_analysis.get("rubric", []),
        "matched_keywords": fit_analysis.get("matched_keywords", []),
        "missing_keywords": fit_analysis.get("missing_keywords", []),
        "drafted_answers": drafted_answers,
        "resume_path": job.resume_path,
        "notes": job.notes,
        "user_fit_score": job.user_fit_score,
        "user_grade_note": job.user_grade_note,
        "listing_url": job.listing_url,
        "posted_at": job.posted_at,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }
    if deduplicated is not None:
        payload["deduplicated"] = deduplicated
    return payload


async def _best_effort_fetch_jd(url: str) -> str:
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=3.0) as client:
            resp = await client.get(url)
            if resp.status_code >= 400:
                return ""
            text = _HTML_TAG_RE.sub(" ", resp.text)
            return " ".join(text.split())[:8000]
    except (httpx.HTTPError, ValueError):
        return ""


def _sync_pdf_into_resumes_dir(pdf_path: Path, profile_store: ProfileStore) -> str:
    """Ensure a verified PDF resides inside resumes_dir and return its relative POSIX path."""
    resumes_dir = profile_store.resumes_dir.resolve()
    resumes_dir.mkdir(parents=True, exist_ok=True)
    resolved_pdf = pdf_path.resolve()
    try:
        profile_store._assert_is_pdf_file(resolved_pdf)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if resolved_pdf.is_relative_to(resumes_dir) and resolved_pdf != resumes_dir:
        return resolved_pdf.relative_to(resumes_dir).as_posix()

    tailored_dir = (resumes_dir / "tailored").resolve()
    tailored_dir.mkdir(parents=True, exist_ok=True)
    dest = (tailored_dir / resolved_pdf.name).resolve()
    if not dest.is_relative_to(resumes_dir):
        raise HTTPException(
            status_code=400,
            detail="Invalid tailored PDF filename.",
        )
    shutil.copy2(resolved_pdf, dest)
    return dest.relative_to(resumes_dir).as_posix()


def _validate_job_resume_path(
    raw_path: str,
    profile_store: ProfileStore,
    bridge: CareerOpsBridge,
) -> str:
    candidate = Path(raw_path)
    if ".." in candidate.parts:
        raise HTTPException(status_code=400, detail="Invalid resume_path: path traversal disallowed.")

    resumes_dir = profile_store.resumes_dir.resolve()
    if not candidate.is_absolute():
        try:
            resolved = profile_store.resolve_resume_path(raw_path)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return resolved.relative_to(resumes_dir).as_posix()

    resolved = candidate.resolve()
    allowed_roots = (
        resumes_dir,
        (bridge.settings.career_ops_dir / "output").resolve(),
    )
    if not any(resolved.is_relative_to(root) for root in allowed_roots):
        raise HTTPException(
            status_code=400,
            detail="resume_path must reside inside resumes_dir or career-ops output directory.",
        )
    if not resolved.is_file():
        raise HTTPException(status_code=400, detail=f"Resume PDF not found: {resolved}")
    return _sync_pdf_into_resumes_dir(resolved, profile_store)


@router.get("")
def list_jobs(
    request: Request,
    status: str | None = Query(default=None),
) -> list[dict[str, Any]]:
    """List tracked jobs, optionally filtered by JobStatus."""
    db_session_factory = request.app.state.db_session_factory
    stmt = select(Job)
    if status:
        try:
            validated_status = JobStatus(status)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid job status: {status}") from exc
        stmt = stmt.where(Job.status == validated_status.value)

    stmt = stmt.order_by(
        Job.fit_score.desc().nullslast(),
        Job.updated_at.desc(),
        Job.id.desc(),
    )
    with db_session_factory() as session:
        jobs = list(session.scalars(stmt).all())
    # Canadian jobs (local first) above US ones; fit score order kept within each.
    home = home_area()
    jobs.sort(key=lambda j: {0: 0, 1: 0, 2: 1}.get(location_rank(j.location, j.url, home), 2))
    return [serialize_job(job) for job in jobs]


@router.post("/stage-url")
async def stage_url(request: Request, payload: StageUrlRequest) -> dict[str, Any]:
    """Canonicalize URL, deduplicate against SQLite, and evaluate via Gatekeeper."""
    db_session_factory = request.app.state.db_session_factory
    gatekeeper: Gatekeeper = request.app.state.gatekeeper

    try:
        try:
            canonical_url = await unwrap_and_canonicalize(payload.url)
        except httpx.HTTPError:
            canonical_url = _canonicalize_url(payload.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with db_session_factory() as session:
        existing = session.scalar(select(Job).where(Job.url == canonical_url))
        if existing is not None:
            return serialize_job(existing, deduplicated=True)

    jd_text = (payload.jd_text or "").strip()
    if not jd_text:
        jd_text = await _best_effort_fetch_jd(canonical_url)

    company = (payload.company or _company_from_url(canonical_url)).strip() or "Unknown"
    title = (payload.title or _title_from_url(canonical_url) or "Engineering Intern / Co-op").strip()

    result = await gatekeeper.evaluate(
        job_title=title,
        company=company,
        jd_text=jd_text,
    )

    with db_session_factory() as session:
        # Re-check in case of concurrent insert while Gatekeeper ran
        existing = session.scalar(select(Job).where(Job.url == canonical_url))
        if existing is not None:
            return serialize_job(existing, deduplicated=True)

        job = Job(
            url=canonical_url,
            title=title,
            company=company,
            location=(payload.location or "").strip() or None,
            source=payload.source,
            ats_type=detect_ats(canonical_url),
            description=jd_text or None,
            status=JobStatus.SCOUTED.value,
        )
        apply_gatekeeper_result(job, result)
        if payload.promote_to_ready and job.status == JobStatus.SCOUTED.value:
            job.transition_to(JobStatus.READY_FOR_REVIEW)

        session.add(job)
        try:
            session.commit()
        except IntegrityError:
            # Same URL inserted concurrently (e.g. by the scout daemon): return that row.
            session.rollback()
            existing = session.scalars(select(Job).where(Job.url == canonical_url)).first()
            if existing is None:
                raise
            return serialize_job(existing, deduplicated=True)
        session.refresh(job)
        training_data.log_grade(
            job.id, title, company, jd_text, result, training_data.grader_name(gatekeeper)
        )
        return serialize_job(job, deduplicated=False)


@router.get("/grades/export")
def export_grades(request: Request) -> list[dict[str, Any]]:
    """Every job you graded, with the AI's grade beside yours: training/eval data."""
    db_session_factory = request.app.state.db_session_factory
    with db_session_factory() as session:
        graded = session.scalars(
            select(Job).where(Job.user_fit_score.is_not(None)).order_by(Job.updated_at.desc())
        ).all()
        return [
            {
                "id": j.id,
                "title": j.title,
                "company": j.company,
                "url": j.url,
                "description": j.description,
                "user_fit_score": j.user_fit_score,
                "user_grade_note": j.user_grade_note,
                "ai_fit_score": j.fit_score,
                "ai_rubric": _safe_json_loads(j.fit_analysis_json, {}).get("rubric", [])
                if isinstance(_safe_json_loads(j.fit_analysis_json, {}), dict)
                else [],
            }
            for j in graded
        ]


@router.get("/{job_id}")
def get_job(request: Request, job_id: int) -> dict[str, Any]:
    """Fetch a single job by ID."""
    db_session_factory = request.app.state.db_session_factory
    with db_session_factory() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        return serialize_job(job)


@router.patch("/{job_id}")
def update_job(
    request: Request,
    job_id: int,
    payload: JobUpdateRequest,
) -> dict[str, Any]:
    """Update drafted answers, Kanban status (enforcing state machine), notes, or resume."""
    db_session_factory = request.app.state.db_session_factory
    profile_store: ProfileStore = request.app.state.profile_store
    bridge: CareerOpsBridge = request.app.state.career_ops_bridge

    with db_session_factory() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

        if payload.status is not None and payload.status.value != job.status:
            try:
                job.transition_to(payload.status)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

        if payload.drafted_answers is not None:
            job.drafted_answers_json = json.dumps(payload.drafted_answers)
        if payload.resume_path is not None:
            job.resume_path = (
                _validate_job_resume_path(payload.resume_path, profile_store, bridge)
                if payload.resume_path.strip()
                else None
            )
        if payload.notes is not None:
            job.notes = payload.notes
        if payload.title is not None:
            job.title = payload.title.strip() or job.title
        if payload.company is not None:
            job.company = payload.company.strip() or job.company
        if payload.location is not None:
            job.location = payload.location.strip() or None
        if payload.clear_user_grade:
            job.user_fit_score = None
            job.user_grade_note = None
        else:
            if payload.user_fit_score is not None:
                job.user_fit_score = payload.user_fit_score
            if payload.user_grade_note is not None:
                job.user_grade_note = payload.user_grade_note.strip() or None
            if (
                payload.user_fit_score is not None
                and payload.user_fit_score < USER_GRADE_REJECT_BELOW
            ):
                reject_by_user(job, _user_grade_reason(job))

        session.commit()
        session.refresh(job)
        return serialize_job(job)


@router.post("/{job_id}/reject")
def reject_job(request: Request, job_id: int, payload: RejectRequest | None = None) -> dict[str, Any]:
    """One-click "not for me": move the job to Rejected and out of the queue."""
    with request.app.state.db_session_factory() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        reason = "Rejected by you" + (f": {payload.reason}" if payload and payload.reason else "")
        if not reject_by_user(job, reason):
            raise HTTPException(status_code=409, detail=f"Job {job_id} can't be rejected from {job.status}")
        session.commit()
        session.refresh(job)
        return serialize_job(job)


@router.post("/{job_id}/generate-pdf")
async def generate_tailored_pdf(request: Request, job_id: int) -> dict[str, Any]:
    """Generate a fact-checked tailored CV PDF via CareerOpsBridge for this job."""
    db_session_factory = request.app.state.db_session_factory
    bridge: CareerOpsBridge = request.app.state.career_ops_bridge
    profile_store: ProfileStore = request.app.state.profile_store

    with db_session_factory() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        company = job.company
        jd_text = job.description or ""

    result = await bridge.generate_tailored_pdf(
        job_id=job_id,
        company=company,
        jd_text=jd_text,
    )

    stored_resume_path: str | None = None
    if result.fact_check_passed:
        stored_resume_path = _sync_pdf_into_resumes_dir(result.pdf_path, profile_store)
        with db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is not None:
                job.resume_path = stored_resume_path
                session.commit()

    return {
        "pdf_path": str(result.pdf_path),
        "resume_path": stored_resume_path,
        "used_fallback": result.used_fallback,
        "fact_check_passed": result.fact_check_passed,
        "diff_report": result.diff_report,
    }


_HOST_PREFIXES = {
    "www", "careers", "career", "jobs", "job", "apply", "en", "boards", "join",
    "recruiting", "recruit", "hire", "talent", "external", "ats",
}


def _company_from_url(url: str) -> str:
    """www.asml.com -> Asml (not "Www"); careers.example.com -> Example."""
    labels = [x for x in (urlparse(url).hostname or "").split(".") if x]
    while len(labels) > 2 and labels[0] in _HOST_PREFIXES:
        labels = labels[1:]
    return labels[0].title() if labels else "Company"


def _title_from_url(url: str) -> str:
    """.../internship-electrical-engineer-j00358224 -> Internship Electrical Engineer."""
    parts = [p for p in urlparse(url).path.split("/") if p]
    if not parts:
        return ""
    words = [w for w in re.split(r"[-_]+", parts[-1]) if w and not re.search(r"\d", w)]
    if len(words) < 2 or len(" ".join(words)) > 90:
        return ""
    return " ".join(w if w.isupper() else w.capitalize() for w in words)
