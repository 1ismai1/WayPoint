"""US jobs only at companies known to host J-1 interns (user rule, 2026-12-08)."""

from app.db.models import Job, JobStatus
from app.db.session import init_db
from app.services.j1_hosts import J1_REJECT_REASON, is_known_j1_host, j1_block_reason


def test_known_hosts_match_with_suffixes_and_longer_names():
    assert is_known_j1_host("NVIDIA Corporation")
    assert is_known_j1_host("Rivian and Volkswagen Group Technologies")
    assert is_known_j1_host("Analog Devices, Inc.")
    assert not is_known_j1_host("Brady Corporation")
    assert not is_known_j1_host("Amdocs")  # "amd" must be a whole word


def test_block_only_us_jobs_at_unknown_companies():
    assert j1_block_reason("Brady Corporation", "Milwaukee, WI", None, "Firmware intern") == J1_REJECT_REASON
    assert j1_block_reason("Brady Corporation", "Toronto, ON", None, "Firmware co-op") is None
    assert j1_block_reason("NVIDIA", "Santa Clara, CA", None, "Firmware intern") is None
    assert j1_block_reason("Acme", None, None, "Firmware intern") is None  # unknown country
    jd = "We host international interns on a J-1 visa."
    assert j1_block_reason("Brady Corporation", "Milwaukee, WI", None, jd) is None


def test_startup_rejects_existing_us_non_hosts_unless_you_graded_70(tmp_path):
    from app.main import _reject_stale_scored_jobs

    sf = init_db(tmp_path / "t.db")
    with sf() as session:
        for n, (company, user_grade) in enumerate((("Brady", None), ("Brady Two", 80), ("NVIDIA", None))):
            session.add(Job(
                url=f"https://x.example.com/{n}", title="Firmware Engineer Intern", company=company,
                location="Milwaukee, WI", description="Firmware intern", status=JobStatus.SCOUTED.value,
                fit_score=85, user_fit_score=user_grade,
            ))
        session.commit()
        _reject_stale_scored_jobs(session)
        by_company = {j.company: (j.status, j.dealbreaker_reason) for j in session.query(Job).all()}
    assert by_company["Brady"] == (JobStatus.REJECTED.value, J1_REJECT_REASON)
    assert by_company["Brady Two"][0] == JobStatus.SCOUTED.value
    assert by_company["NVIDIA"][0] == JobStatus.SCOUTED.value
