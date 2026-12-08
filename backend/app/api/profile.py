from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.db.models import LearnedAnswer
from app.services.credential_store import CredentialStore
from app.services.memory_store import MemoryStore
from app.services.profile_store import CandidateProfile, ProfileStore

router = APIRouter(prefix="/api", tags=["profile"])


class LearnedAnswerCreateRequest(BaseModel):
    """Payload for adding or updating a learned screening-question answer."""

    question_text: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    field_type: str = "text"
    ats_scope: str = "*"


class CredentialsUpsertRequest(BaseModel):
    """Payload for storing ATS credentials in OS keyring (write-only for password)."""

    scope: str = Field(default="default", min_length=1)
    email: str = Field(min_length=1)
    password: str = Field(min_length=1)


def _serialize_learned_answer(entry: LearnedAnswer) -> dict[str, Any]:
    return {
        "id": entry.id,
        "question_key": entry.question_key,
        "question_text": entry.question_text,
        "field_type": entry.field_type,
        "answer": entry.answer,
        "ats_scope": entry.ats_scope,
        "use_count": entry.use_count,
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
        "updated_at": entry.updated_at.isoformat() if entry.updated_at else None,
    }


@router.get("/profile")
def get_profile(request: Request) -> dict[str, Any]:
    """Load the candidate profile JSON."""
    profile_store: ProfileStore = request.app.state.profile_store
    return profile_store.load().model_dump(mode="json")


@router.put("/profile")
def update_profile(request: Request, payload: CandidateProfile) -> dict[str, Any]:
    """Validate and persist the candidate profile to profile.local.json."""
    profile_store: ProfileStore = request.app.state.profile_store
    profile_store.save(payload)
    return payload.model_dump(mode="json")


@router.get("/learned-answers")
def list_learned_answers(request: Request) -> list[dict[str, Any]]:
    """List all learned screening answers stored in SQLite."""
    memory_store: MemoryStore = request.app.state.memory_store
    return [_serialize_learned_answer(item) for item in memory_store.list_all()]


@router.post("/learned-answers")
def upsert_learned_answer(
    request: Request,
    payload: LearnedAnswerCreateRequest,
) -> dict[str, Any]:
    """Create or update a learned screening answer."""
    memory_store: MemoryStore = request.app.state.memory_store
    question = payload.question_text.strip()
    answer = payload.answer.strip()
    if not question or not answer:
        raise HTTPException(
            status_code=422,
            detail="question_text and answer must not be blank.",
        )
    entry = memory_store.record_answer(
        question_text=question,
        field_type=payload.field_type.strip() or "text",
        answer=answer,
        ats_scope=payload.ats_scope.strip() or "*",
    )
    return _serialize_learned_answer(entry)


@router.delete("/learned-answers/{answer_id}")
def delete_learned_answer(request: Request, answer_id: int) -> dict[str, Any]:
    """Delete a learned answer by ID."""
    memory_store: MemoryStore = request.app.state.memory_store
    if not memory_store.delete(answer_id):
        raise HTTPException(status_code=404, detail=f"LearnedAnswer {answer_id} not found")
    return {"deleted": True, "id": answer_id}


@router.get("/credentials")
def list_credentials(request: Request) -> list[dict[str, Any]]:
    """Return configured ATS credential scopes and emails; NEVER returns passwords."""
    credential_store: CredentialStore = request.app.state.credential_store
    return [
        {
            "scope": str(item["scope"]),
            "configured": True,
            "email": str(item["email"]),
        }
        for item in credential_store.list_configured_scopes()
    ]


@router.put("/credentials")
def save_credentials(
    request: Request,
    payload: CredentialsUpsertRequest,
) -> dict[str, Any]:
    """Write ATS credentials to OS keyring and return sanitized metadata only."""
    credential_store: CredentialStore = request.app.state.credential_store
    email = payload.email.strip()
    if not email or not payload.password:
        raise HTTPException(
            status_code=422,
            detail="email and password must not be blank.",
        )
    credential_store.set_credentials(
        scope=payload.scope,
        email=email,
        password=payload.password,
    )
    norm_scope = credential_store.normalize_scope(payload.scope)
    return {
        "scope": norm_scope,
        "configured": True,
        "email": email,
    }


@router.delete("/credentials/{scope}")
def remove_credentials(request: Request, scope: str) -> dict[str, Any]:
    """Delete stored credentials for an exact scope from OS keyring."""
    credential_store: CredentialStore = request.app.state.credential_store
    norm_scope = credential_store.normalize_scope(scope)
    deleted = credential_store.delete_credentials(norm_scope)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Credential scope '{norm_scope}' not found")
    return {"deleted": True, "scope": norm_scope}


@router.get("/profile/resumes")
def list_profile_resumes(request: Request) -> dict[str, list[str]]:
    """List verified .pdf resume files available inside resumes_dir."""
    profile_store: ProfileStore = request.app.state.profile_store
    return {"resumes": profile_store.list_resumes()}


@router.get("/credentials/inbox/test")
async def check_inbox_login(request: Request) -> dict[str, Any]:
    """Check the Gmail app password saved under scope "inbox" (never returns it)."""
    import asyncio

    from app.services.inbox_verifier import InboxVerifier

    verifier = InboxVerifier(request.app.state.credential_store)
    if not verifier.is_configured():
        return {"configured": False, "ok": False}
    ok = await asyncio.to_thread(verifier.test_login)
    return {"configured": True, "ok": ok}
