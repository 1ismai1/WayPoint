"""Grade the same jobs with several Ollama models and compare them with your own grades.

Read-only: nothing is written to the database. Run from C:\\WayPoint\\backend:

    .\\.venv\\Scripts\\python.exe scripts\\compare_graders.py
    .\\.venv\\Scripts\\python.exe scripts\\compare_graders.py --limit 5 --models qwen3:8b qwen4:35b-a3b
    .\\.venv\\Scripts\\python.exe scripts\\compare_graders.py --ids 15 18 20

Picks the jobs you graded first (in the app: open a job, "Your grade"), then other
scored intern jobs. Each model sees your grades as calibration examples, except
for the job being graded.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.config import settings as base_settings  # noqa: E402
from app.db.models import Job  # noqa: E402
from app.db.session import init_db  # noqa: E402
from app.services.gatekeeper import Gatekeeper  # noqa: E402
from app.services.llm_client import OllamaClient  # noqa: E402
from app.services.profile_store import ProfileStore  # noqa: E402


def _pick_jobs(session, ids: list[int] | None, limit: int) -> list[Job]:
    if ids:
        return [j for j in (session.get(Job, i) for i in ids) if j is not None]
    graded = session.scalars(
        select(Job).where(Job.user_fit_score.is_not(None)).order_by(Job.updated_at.desc())
    ).all()
    picked = list(graded[:limit])
    if len(picked) < limit:
        others = session.scalars(
            select(Job)
            .where(Job.user_fit_score.is_(None), Job.description.is_not(None))
            .order_by(Job.id.desc())
            .limit(limit * 5)
        ).all()
        picked += [j for j in others if j.description.strip()][: limit - len(picked)]
    return picked


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--models", nargs="+", default=["qwen3:8b", base_settings.ollama_reasoning_model])
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--ids", nargs="*", type=int)
    args = parser.parse_args()

    session_factory = init_db(base_settings.sqlite_path)
    with session_factory() as session:
        jobs = _pick_jobs(session, args.ids, args.limit)
        rows = [(j.id, j.title, j.company, j.description or "", j.user_fit_score) for j in jobs]
        examples = [
            {"title": j.title, "company": j.company, "description": j.description,
             "grade": j.user_fit_score, "note": j.user_grade_note}
            for j in session.scalars(
                select(Job).where(Job.user_fit_score.is_not(None)).order_by(Job.updated_at.desc()).limit(20)
            ).all()
        ]
    if not rows:
        print("No jobs to compare yet.")
        return

    profile_store = ProfileStore()
    results: dict[str, dict[int, int | str]] = {}
    timings: dict[str, float] = {}
    for model in args.models:
        settings = base_settings.model_copy(update={"ollama_scoring_model": model})
        gk = Gatekeeper(
            llm_client=OllamaClient(settings=settings),
            profile_store=profile_store,
            threshold=settings.fit_score_threshold,
            examples_provider=lambda: examples,
        )
        results[model] = {}
        started = time.monotonic()
        for job_id, title, company, description, _ in rows:
            print(f"  {model}: grading #{job_id} {title[:50]}...", flush=True)
            try:
                res = await gk.evaluate(job_title=title, company=company, jd_text=description)
                results[model][job_id] = res.fit_score
            except Exception as exc:  # noqa: BLE001
                results[model][job_id] = f"ERR {type(exc).__name__}"
        timings[model] = (time.monotonic() - started) / len(rows)

    print()
    header = f"{'id':>4}  {'job':<44} {'you':>4}" + "".join(f"  {m[:14]:>14}" for m in args.models)
    print(header)
    print("-" * len(header))
    for job_id, title, company, _, mine in rows:
        label = f"{company[:14]} - {title}"[:44]
        line = f"{job_id:>4}  {label:<44} {mine if mine is not None else '-':>4}"
        line += "".join(f"  {str(results[m][job_id]):>14}" for m in args.models)
        print(line)
    print()
    for model in args.models:
        diffs = [
            abs(results[model][jid] - mine)
            for jid, *_rest, mine in rows
            if mine is not None and isinstance(results[model][jid], int)
        ]
        gap = f"avg gap from your grades: {sum(diffs) / len(diffs):.0f} pts" if diffs else "grade some jobs to see the gap"
        print(f"{model}: {timings[model]:.0f}s per job, {gap}")


if __name__ == "__main__":
    asyncio.run(main())
