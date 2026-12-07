import re
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db.models import LearnedAnswer


def normalize_question(question_text: str) -> str:
    """Normalize a screening question into a deterministic punctuation-free key."""
    cleaned = re.sub(r"[^a-z0-9\s]", " ", question_text.lower())
    return " ".join(cleaned.split())


class MemoryStore:
    """Stores and recalls human-corrected screening question answers in SQLite."""

    def __init__(self, session_factory: sessionmaker) -> None:
        self._session_factory = session_factory

    def record_answer(
        self,
        question_text: str,
        field_type: str,
        answer: str,
        ats_scope: str = "*",
    ) -> LearnedAnswer:
        """Record or update a learned answer for a normalized question + ATS scope."""
        key = normalize_question(question_text)
        scope = (ats_scope or "*").strip().lower() or "*"
        now = datetime.now(timezone.utc)

        with self._session_factory() as session:
            existing = session.scalar(
                select(LearnedAnswer).where(
                    LearnedAnswer.question_key == key,
                    LearnedAnswer.ats_scope == scope,
                )
            )
            if existing is not None:
                existing.question_text = question_text
                existing.field_type = field_type
                existing.answer = answer
                existing.use_count += 1
                existing.updated_at = now
                entry = existing
            else:
                entry = LearnedAnswer(
                    question_key=key,
                    question_text=question_text,
                    field_type=field_type,
                    answer=answer,
                    ats_scope=scope,
                    use_count=1,
                    created_at=now,
                    updated_at=now,
                )
                session.add(entry)
            session.commit()
            session.refresh(entry)
            return entry

    def lookup_best(self, question_text: str, ats_scope: str = "*") -> str | None:
        """Recall the best answer, preferring exact ATS scope then wildcard '*'."""
        key = normalize_question(question_text)
        if not key:
            return None
        scope = (ats_scope or "*").strip().lower() or "*"

        with self._session_factory() as session:
            if scope != "*":
                scoped = session.scalar(
                    select(LearnedAnswer).where(
                        LearnedAnswer.question_key == key,
                        LearnedAnswer.ats_scope == scope,
                    )
                )
                if scoped is not None:
                    return scoped.answer

            wildcard = session.scalar(
                select(LearnedAnswer).where(
                    LearnedAnswer.question_key == key,
                    LearnedAnswer.ats_scope == "*",
                )
            )
            if wildcard is not None:
                return wildcard.answer

            fallback = session.scalar(
                select(LearnedAnswer)
                .where(LearnedAnswer.question_key == key)
                .order_by(LearnedAnswer.use_count.desc(), LearnedAnswer.updated_at.desc())
            )
            return fallback.answer if fallback is not None else None

    def list_all(self) -> list[LearnedAnswer]:
        """List all learned answers ordered by most recently updated."""
        with self._session_factory() as session:
            return list(
                session.scalars(
                    select(LearnedAnswer).order_by(
                        LearnedAnswer.updated_at.desc(), LearnedAnswer.id.desc()
                    )
                ).all()
            )

    def delete(self, answer_id: int) -> bool:
        """Delete a learned answer by ID, returning True if deleted."""
        with self._session_factory() as session:
            entry = session.get(LearnedAnswer, answer_id)
            if entry is None:
                return False
            session.delete(entry)
            session.commit()
            return True
