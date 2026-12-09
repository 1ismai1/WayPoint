"""Term length read from the posting text, and employer dates over job-board repost dates."""
import json
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.db.models import Job, JobStatus
from app.db.session import init_db
from app.services.daemon.worker import AutopilotWorker
from app.services.gatekeeper import TERM_MISMATCH_MAX_SCORE, Gatekeeper
from app.services.posting_date_finder import date_from_html, normalize_date
from app.services.term_detector import detect_term_months, term_label

TODAY = date(2026, 12, 8)
CELESTICA_JD = "Req ID: 140556\n\nCity: Austin\n\n3 Month Internship\n\nAs a global technology leader"


@pytest.mark.parametrize(
    ("title", "jd", "months"),
    [
        ("Student Intern, Software & Hardware Engineer", CELESTICA_JD, [3]),
        ("Firmware Co-op (4 or 8 months)", "", [4, 8]),
        ("Embedded Co-op", "This is a 4, 8, 12 or 16 month co-op term.", [4, 8, 12, 16]),
        ("Intern", "Our 12-week summer internship program", [3]),
        ("Intern", "Requires 6 months of experience with C. 16-week work term.", [4]),
        ("Intern", "This internship is three (3) months long", [3]),
        ("Co-op", "Term: Summer 2027 (4 months)", [4]),
        ("Co-op", "an eight-month co-op", [8]),
        ("Intern", "Duration: 6 months", [6]),
        # not terms
        ("Intern", "Must be graduating in 6 months.", []),
        ("Intern", "Must be within 12 months of graduation.", []),
        ("Intern", "uses 8/16-bit MCUs", []),
        ("Intern", "Benefits: 2 weeks paid vacation for interns", []),
    ],
)
def test_detect_term_months(title, jd, months):
    assert detect_term_months(title, jd) == months


def test_term_label_prefers_wanted_terms():
    assert term_label([4, 8, 12]) == "4"
    assert term_label([8, 12]) == "8"
    assert term_label([3]) == "3"
    assert term_label([3, 6]) == "3-6"
    assert term_label([]) is None


def _gatekeeper(llm_reply: dict) -> Gatekeeper:
    llm = MagicMock()
    llm.chat_json = AsyncMock(return_value=llm_reply)
    profile_store = MagicMock()
    profile_store.to_llm_context.return_value = {}
    return Gatekeeper(llm_client=llm, profile_store=profile_store, threshold=70)


@pytest.mark.asyncio
async def test_three_month_internship_shown_as_3_and_graded_normally():
    # The model rounded the 3-month internship to "4" (the old allowed values).
    gk = _gatekeeper({"term_months": "4", "fit_score": 85, "career_ops_tier": 1})
    res = await gk.evaluate("Student Intern, Software & Hardware Engineer", "Celestica", CELESTICA_JD)
    assert res.term_months == "3"
    assert res.term_unknown is False
    assert res.fit_score == 85  # 3-month internships are wanted: no cap
    assert res.decision == "READY_FOR_REVIEW"


@pytest.mark.asyncio
async def test_model_term_outside_old_values_is_kept():
    gk = _gatekeeper({"term_months": 10, "fit_score": 80, "career_ops_tier": 1})
    res = await gk.evaluate("Firmware Intern", "Acme", "Work on STM32 firmware.")
    assert res.term_months == "10"
    assert res.fit_score == TERM_MISMATCH_MAX_SCORE


@pytest.mark.asyncio
async def test_six_month_coop_goes_through():
    gk = _gatekeeper({"term_months": 6, "fit_score": 85, "career_ops_tier": 1})
    res = await gk.evaluate("Firmware Co-op", "Acme", "A 6-month co-op on STM32 firmware.")
    assert res.term_months == "6" and res.fit_score == 85 and res.decision == "READY_FOR_REVIEW"


@pytest.mark.asyncio
async def test_wanted_term_not_capped():
    gk = _gatekeeper({"term_months": "4", "fit_score": 85, "career_ops_tier": 1})
    res = await gk.evaluate("Firmware Co-op", "Acme", "A 4-month co-op term on STM32 firmware.")
    assert res.term_months == "4" and res.fit_score == 85 and res.decision == "READY_FOR_REVIEW"


def test_written_dates_parse():
    assert normalize_date("Sat Nov 21 02:01:00 UTC 2026", TODAY) == "2026-11-21"  # SuccessFactors meta
    assert normalize_date("Nov 21, 2026", TODAY) == "2026-11-21"
    assert normalize_date("21 November 2026", TODAY) == "2026-11-21"
    assert normalize_date("June 2027", TODAY) is None


def test_successfactors_page_date():
    page = (
        '<meta itemprop="datePosted" content="Sat Nov 21 02:01:00 UTC 2026">'
        '<p class="jobDate" id="job-date"><strong>Date: </strong>Nov 21, 2026 </p>'
        "<p><strong>Start Date:</strong> June 2027</p>"
    )
    assert date_from_html(page, TODAY) == "2026-11-21"
    assert date_from_html('<p class="jobDate"><strong>Date: </strong>Nov 21, 2026 </p>', TODAY) == "2026-11-21"
    assert date_from_html("<p>Start date: Dec 1, 2026</p><p>Closing date: Dec 2, 2026</p>", TODAY) is None


def _worker(tmp_path, html: str) -> tuple[AutopilotWorker, object]:
    sf = init_db(tmp_path / "t.db")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "careers.example.com":
            return httpx.Response(200, text=html, headers={"content-type": "text/html"})
        return httpx.Response(404)

    worker = AutopilotWorker(
        db_session_factory=sf,
        gatekeeper=MagicMock(),
        orchestrator=MagicMock(),
        jd_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return worker, sf


@pytest.mark.asyncio
async def test_board_repost_date_replaced_by_earlier_employer_date(tmp_path):
    worker, sf = _worker(tmp_path, '<p class="jobDate"><strong>Date: </strong>Nov 21, 2026</p>')
    with sf() as session:
        session.add(Job(
            url="https://careers.example.com/job/1", listing_url="https://www.linkedin.com/jobs/view/4481910544",
            source="jobspy:linkedin", title="Intern", company="Acme", status=JobStatus.SCOUTED.value,
            posted_at="2026-12-06",
        ))
        # employer-sourced date: never re-checked
        session.add(Job(
            url="https://careers.example.com/job/2", source="greenhouse", title="Intern", company="Acme",
            status=JobStatus.SCOUTED.value, posted_at="2026-12-06",
        ))
        session.commit()
    counters = await worker.backfill_posted_dates()
    with sf() as session:
        dates = {j.url[-1]: j.posted_at for j in session.query(Job).all()}
    assert dates == {"1": "2026-11-21", "2": "2026-12-06"}
    assert counters["found"] == 1


@pytest.mark.asyncio
async def test_board_date_kept_when_employer_date_is_later(tmp_path):
    worker, sf = _worker(tmp_path, '<p class="jobDate"><strong>Date: </strong>Dec 7, 2026</p>')
    with sf() as session:
        session.add(Job(
            url="https://careers.example.com/job/1", listing_url="https://www.linkedin.com/jobs/view/1234567",
            source="jobspy:linkedin", title="Intern", company="Acme", status=JobStatus.SCOUTED.value,
            posted_at="2026-12-01",
        ))
        session.commit()
    await worker.backfill_posted_dates()
    with sf() as session:
        assert session.query(Job).one().posted_at == "2026-12-01"


def test_startup_recheck_fixes_shown_term_without_capping_3_months(tmp_path):
    from app.main import _recheck_stated_terms

    sf = init_db(tmp_path / "t.db")
    with sf() as session:
        session.add(Job(
            url="https://careers.example.com/job/1", title="Student Intern", company="Celestica",
            description=CELESTICA_JD, status=JobStatus.READY_FOR_REVIEW.value, fit_score=72,
            career_ops_tier=2, fit_analysis_json=json.dumps({"term_months": "4", "term_unknown": False}),
        ))
        session.commit()
        _recheck_stated_terms(session)
        job = session.query(Job).one()
        assert json.loads(job.fit_analysis_json)["term_months"] == "3"
        assert job.fit_score == 72
        assert job.status == JobStatus.READY_FOR_REVIEW.value  # status left alone


def test_startup_recheck_caps_10_month_term(tmp_path):
    from app.main import _recheck_stated_terms

    sf = init_db(tmp_path / "t.db")
    with sf() as session:
        session.add(Job(
            url="https://careers.example.com/job/1", title="Co-op", company="Acme",
            description="10 month intern/co-op (01/05/2027 to 10/30/2027)", status=JobStatus.SCOUTED.value,
            fit_score=80, career_ops_tier=1, fit_analysis_json=json.dumps({"term_months": "unknown"}),
        ))
        session.commit()
        _recheck_stated_terms(session)
        job = session.query(Job).one()
        assert json.loads(job.fit_analysis_json)["term_months"] == "10"
        assert job.fit_score == TERM_MISMATCH_MAX_SCORE


def test_startup_keeps_job_capped_by_old_6_month_rule(tmp_path):
    from app.main import _reject_stale_scored_jobs

    sf = init_db(tmp_path / "t.db")
    with sf() as session:
        for n, term in ((1, "6"), (2, "10")):
            session.add(Job(
                url=f"https://careers.example.com/job/{n}", title="Firmware Co-op", company="Acme",
                description="co-op", status=JobStatus.SCOUTED.value, fit_score=TERM_MISMATCH_MAX_SCORE,
                fit_analysis_json=json.dumps({"term_months": term}),
            ))
        session.commit()
        _reject_stale_scored_jobs(session)
        statuses = {j.url[-1]: j.status for j in session.query(Job).all()}
        assert statuses == {"1": JobStatus.SCOUTED.value, "2": JobStatus.REJECTED.value}


def test_successfactors_posting_start_date_month_first_on_us_pages():
    from app.services.posting_date_finder import numeric_date

    page = (
        '<html lang="en-US"><span class="joblayouttoken-label">Posting Start Date: </span> '
        '<span xml:lang="en-US" lang="en-US">10/9/26 </span></html>'
    )
    assert date_from_html(page, TODAY) == "2026-10-09"  # Bombardier, en_US: Oct 9
    assert date_from_html(page.replace("en-US", "en-GB"), TODAY) == "2026-09-10"
    # No locale: a reading in the future is dropped, otherwise month first.
    assert numeric_date("12/11/26", TODAY) == "2026-11-12"
    assert numeric_date("25/11/2026", TODAY) == "2026-11-25"
    assert numeric_date("10/9/26", TODAY) == "2026-10-09"
    assert date_from_html("<p>Start date: 1/5/26</p>", TODAY) is None


@pytest.mark.asyncio
async def test_indeed_dated_job_on_employer_url_gets_employer_date(tmp_path):
    page = '<html lang="en-US"><span>Posting Start Date: </span><span lang="en-US">10/9/26</span></html>'
    worker, sf = _worker(tmp_path, page)
    with sf() as session:
        session.add(Job(
            url="https://careers.example.com/job/16247-en_US/", source="jobspy:indeed", title="Intern",
            company="Acme", status=JobStatus.AWAITING_SUBMIT.value, posted_at="2026-12-08",
        ))
        session.commit()
    await worker.backfill_posted_dates()
    with sf() as session:
        assert session.query(Job).one().posted_at == "2026-10-09"
