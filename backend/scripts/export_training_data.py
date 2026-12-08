"""Show how close the fine-tune data is, and write the training files.

    .\\.venv\\Scripts\\python.exe scripts\\export_training_data.py           (counts only)
    .\\.venv\\Scripts\\python.exe scripts\\export_training_data.py --export  (also write files)

Files go to backend/training_data/export/ (git-ignored). Same as
GET http://localhost:8000/api/training/status and /api/training/export.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.config import settings  # noqa: E402
from app.db.models import Job  # noqa: E402
from app.db.session import init_db  # noqa: E402
from app.services import training_data  # noqa: E402
from app.services.profile_store import ProfileStore  # noqa: E402


def _bar(pct: int) -> str:
    return "#" * (pct // 5) + "." * (20 - pct // 5)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", action="store_true", help="write the training files")
    args = parser.parse_args()

    session_factory = init_db(settings.sqlite_path)
    with session_factory() as session:
        jobs = list(session.scalars(select(Job).where(Job.user_fit_score.is_not(None))).all())
        st = training_data.status(jobs)
        f, g = st["fields"], st["grades"]
        print(f"Field answers  [{_bar(f['percent'])}] {f['examples']}/{f['goal']}"
              f"  (your corrections: {f['your_corrections']}, confirmed: {f['confirmed']})")
        print(f"Job grades     [{_bar(g['percent'])}] {g['examples']}/{g['goal']}"
              f"  (your grades: {g['your_grades']})")
        print(f"Logs: {st['folder']}")
        if args.export:
            ctx = ProfileStore().to_llm_context()
            out = training_data.export(jobs, ctx)
            print(f"Wrote {out['fields_chat_rows']} field rows and {out['grades_chat_rows']} grade rows"
                  f" to {out['folder']}")


if __name__ == "__main__":
    main()
