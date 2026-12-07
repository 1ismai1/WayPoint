from datetime import date

from app.services.career_ops_bridge import _parse_pipeline_line, posting_date


def test_posting_date_formats():
    assert posting_date("2026-11-30T12:00:00Z") == "2026-11-30"
    assert posting_date(1764460800000) == "2025-11-30"  # Lever ms epoch
    assert posting_date(date(2026, 12, 1)) == "2026-12-01"  # JobSpy
    assert posting_date(float("nan")) is None
    assert posting_date("") is None
    assert posting_date("yesterday") is None


def test_pipeline_line_keeps_posted_date():
    p = _parse_pipeline_line("- [ ] https://x.test/job/1 | Acme | Firmware Intern | Ottawa | posted: 2026-12-02")
    assert p is not None and p.posted_at == "2026-12-02" and p.location == "Ottawa"
