from datetime import datetime, timezone
from enum import Enum

from sqlalchemy import Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class JobStatus(str, Enum):
    """Lifecycle states for a discovered or manually added job application."""

    SCOUTED = "SCOUTED"
    REJECTED = "REJECTED"
    READY_FOR_REVIEW = "READY_FOR_REVIEW"
    FILLING = "FILLING"
    NEEDS_HUMAN_AUTH = "NEEDS_HUMAN_AUTH"
    AWAITING_SUBMIT = "AWAITING_SUBMIT"
    SUBMITTED = "SUBMITTED"
    SKIPPED = "SKIPPED"
    INTERVIEW = "INTERVIEW"


VALID_TRANSITIONS: dict[JobStatus, set[JobStatus]] = {
    JobStatus.SCOUTED: {JobStatus.REJECTED, JobStatus.READY_FOR_REVIEW},
    JobStatus.READY_FOR_REVIEW: {
        JobStatus.FILLING,
        JobStatus.SKIPPED,
        JobStatus.REJECTED,
    },
    JobStatus.FILLING: {
        JobStatus.NEEDS_HUMAN_AUTH,
        JobStatus.AWAITING_SUBMIT,
        JobStatus.READY_FOR_REVIEW,
    },
    JobStatus.NEEDS_HUMAN_AUTH: {
        JobStatus.FILLING,
        JobStatus.READY_FOR_REVIEW,
        JobStatus.SKIPPED,
    },
    JobStatus.AWAITING_SUBMIT: {
        JobStatus.FILLING,  # "Continue filling" on the open tab
        JobStatus.SUBMITTED,
        JobStatus.SKIPPED,
        JobStatus.READY_FOR_REVIEW,
    },
    JobStatus.SUBMITTED: {JobStatus.INTERVIEW},
    JobStatus.REJECTED: set(),
    JobStatus.SKIPPED: set(),
    JobStatus.INTERVIEW: set(),
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """SQLAlchemy declarative base for Auto Applier models."""


class Job(Base):
    """Tracked job listing and application pipeline state."""

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    url: Mapped[str] = mapped_column(String(2048), unique=True, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    company: Mapped[str] = mapped_column(String(256), nullable=False)
    location: Mapped[str | None] = mapped_column(String(256), nullable=True)
    source: Mapped[str] = mapped_column(String(64), default="manual", nullable=False)
    ats_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), default=JobStatus.SCOUTED.value, nullable=False, index=True
    )
    fit_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    career_ops_tier: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dealbreaker_reason: Mapped[str | None] = mapped_column(String(512), nullable=True)
    fit_analysis_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    drafted_answers_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    resume_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The candidate's own 0-100 grade: shown next to the AI's, fed back to the
    # Gatekeeper as calibration examples, and exportable as training data.
    user_fit_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_grade_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # LinkedIn / Indeed page the job was found on, when url is the employer's own.
    posted_at: Mapped[str | None] = mapped_column(String(32), nullable=True)  # YYYY-MM-DD from source
    listing_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    # Last time we looked for the employer's own posting (job-board jobs only).
    direct_link_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    def __init__(self, **kwargs) -> None:
        kwargs.setdefault("source", "manual")
        status = kwargs.get("status", JobStatus.SCOUTED.value)
        kwargs["status"] = status.value if isinstance(status, JobStatus) else status
        super().__init__(**kwargs)

    def transition_to(self, target: JobStatus | str) -> None:
        """Transition this job to a valid target status, or raise ValueError."""
        current = JobStatus(self.status)
        target_status = target if isinstance(target, JobStatus) else JobStatus(target)
        allowed = VALID_TRANSITIONS.get(current, set())
        if target_status not in allowed:
            raise ValueError(
                f"Invalid JobStatus transition: {current.value} -> {target_status.value}"
            )
        self.status = target_status.value
        self.updated_at = _utcnow()


class LearnedAnswer(Base):
    """Self-learning memory entry captured from human form corrections."""

    __tablename__ = "learned_answers"
    __table_args__ = (
        UniqueConstraint("question_key", "ats_scope", name="uq_learned_question_scope"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    question_key: Mapped[str] = mapped_column(String(512), nullable=False, index=True)
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    field_type: Mapped[str] = mapped_column(String(64), default="text", nullable=False)
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    ats_scope: Mapped[str] = mapped_column(
        String(128), default="*", nullable=False, index=True
    )
    use_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    def __init__(self, **kwargs) -> None:
        kwargs.setdefault("field_type", "text")
        kwargs.setdefault("ats_scope", "*")
        kwargs.setdefault("use_count", 1)
        super().__init__(**kwargs)


class DaemonState(Base):
    """Singleton state for the background autopilot daemon."""

    __tablename__ = "daemon_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), default="afk", nullable=False)
    last_scout_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    current_job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status_message: Mapped[str | None] = mapped_column(String(512), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    def __init__(self, **kwargs) -> None:
        kwargs.setdefault("enabled", False)
        kwargs.setdefault("mode", "afk")
        super().__init__(**kwargs)
