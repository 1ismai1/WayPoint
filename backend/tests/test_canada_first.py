from app.services.auto_apply.choice_answers import location_rank
from app.services.daemon.scout import DEFAULT_JOBSPY_SEARCHES, default_jobspy_searches

HOME = ("Waterloo", "ON")


def test_location_rank():
    assert location_rank("Waterloo, ON, Canada", home=HOME) == 0
    assert location_rank("Toronto, Ontario", home=HOME) == 0
    assert location_rank("Vancouver, BC, Canada", home=HOME) == 1
    assert location_rank("Ottawa, ON") == 1  # no home known: just Canada
    assert location_rank("Remote", home=HOME) == 2
    assert location_rank("Austin, TX", home=HOME) == 3
    assert location_rank("Hamilton, OH", home=HOME) == 3


def test_jobspy_searches_local_then_canada_then_us():
    locs = [s["location"] for s in default_jobspy_searches(HOME)]
    assert locs[0] == "Waterloo, ON"
    first_us = locs.index("United States")
    assert "Canada" in locs[:first_us] and "United States" not in locs[:first_us]
    assert [s["location"] for s in DEFAULT_JOBSPY_SEARCHES][0] == "Canada"
    assert default_jobspy_searches(("", "")) == DEFAULT_JOBSPY_SEARCHES
