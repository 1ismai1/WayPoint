"""Optional second values stay empty (EnerSys / SuccessFactors live run, 2026-12-08)."""

from app.services.auto_apply.tier1.profile_values import _resolve_profile_value
from app.services.profile_store import CandidateProfile

P = CandidateProfile(
    full_name="Alex Test", first_name="Alex", last_name="Test", city="Waterloo",
    province_state="ON", country="Canada", address="1 Main St", phone="+1-555-010-9999",
)


def ask(label: str, fid: str = "x") -> object:
    return _resolve_profile_value({"label": label, "id": fid, "field_type": "text"}, P)


def test_secondary_fields_are_left_empty():
    assert ask("Middle Name", "middleName") is None
    assert ask("Address Line 2", "address2") is None
    assert ask("Alternate Phone", "altPhone") is None
    assert ask("If you have been employed by Example Co or a subsidiary, please provide location and dates") is None


def test_main_fields_still_filled():
    assert ask("Country/Region", "country") == "Canada"  # was "ON"
    assert ask("Province or Territory", "address--countryRegion") == "ON"
    assert ask("Address Line 1", "address1") == "1 Main St"
    assert ask("Phone Number", "phone") == "5550109999"
