"""S3-UC02: input checking for election, race and candidate forms."""

from datetime import date, timedelta

from models.elections import CandidateInput, ElectionInput, RaceInput
from services.security.electionValidation import (
    check_candidate_input,
    check_election_input,
    check_race_input,
    parsed_time,
)

TOMORROW = (date.today() + timedelta(days=1)).isoformat()


def _election(**overrides: object) -> ElectionInput:
    values: dict = {
        "title": "NOV 26 General",
        "polling_date": TOMORROW,
        "start_time": "07:00",
        "end_time": "20:00",
        "precinct_ids": ("1", "2"),
    }
    values.update(overrides)
    return ElectionInput(**values)


def test_election_input_accepts_a_complete_form() -> None:
    clean, errors = check_election_input(_election(title="  NOV  26   General "))
    assert errors == {}
    assert clean.title == "NOV 26 General"
    assert clean.precinct_ids == ("1", "2")


def test_election_input_collects_every_problem_at_once() -> None:
    clean, errors = check_election_input(
        _election(
            title="",
            polling_date="not-a-date",
            start_time="7am",
            end_time="",
            precinct_ids=(),
        )
    )
    assert set(errors) == {
        "title",
        "polling_date",
        "start_time",
        "end_time",
        "precinct_ids",
    }


def test_election_input_rejects_polls_closing_before_opening() -> None:
    _, errors = check_election_input(_election(start_time="20:00", end_time="07:00"))
    assert list(errors) == ["end_time"]


def test_election_input_rejects_past_polling_date_only_when_creating() -> None:
    past = (date.today() - timedelta(days=1)).isoformat()
    _, creating_errors = check_election_input(_election(polling_date=past))
    _, editing_errors = check_election_input(
        _election(polling_date=past), creating=False
    )
    assert list(creating_errors) == ["polling_date"]
    assert editing_errors == {}


def test_election_input_rejects_repeated_and_malformed_precincts() -> None:
    _, repeated = check_election_input(_election(precinct_ids=("1", "1")))
    _, malformed = check_election_input(_election(precinct_ids=("1", "-2")))
    assert list(repeated) == ["precinct_ids"]
    assert list(malformed) == ["precinct_ids"]


def _race(**overrides: object) -> RaceInput:
    values: dict = {
        "election_id": "1",
        "constituency_id": "2",
        "office_name": "US Senate",
        "race_title": "US Senate IA-1",
        "term_length": "6",
        "precinct_ids": ("1",),
    }
    values.update(overrides)
    return RaceInput(**values)


def test_race_input_accepts_a_complete_form() -> None:
    clean, errors = check_race_input(_race())
    assert errors == {}
    assert clean.term_length == "6"


def test_race_input_requires_picks_only_when_creating() -> None:
    bad = _race(election_id="", constituency_id="x")
    _, creating_errors = check_race_input(bad)
    _, editing_errors = check_race_input(bad, creating=False)
    assert set(creating_errors) == {"election_id", "constituency_id"}
    assert editing_errors == {}


def test_race_input_rejects_a_term_outside_the_limit() -> None:
    _, zero = check_race_input(_race(term_length="0"))
    _, huge = check_race_input(_race(term_length="99"))
    assert list(zero) == ["term_length"]
    assert list(huge) == ["term_length"]


def _candidate(**overrides: object) -> CandidateInput:
    values: dict = {
        "race_id": "1",
        "full_name": "Jane Example",
        "party_affiliation": "",
        "biography": "Line one.\nLine two.",
        "platform_summary": "",
    }
    values.update(overrides)
    return CandidateInput(**values)


def test_candidate_input_accepts_optional_fields_left_blank() -> None:
    clean, errors = check_candidate_input(_candidate())
    assert errors == {}
    assert clean.biography == "Line one.\nLine two."


def test_candidate_input_requires_a_name_and_allows_long_text_limits() -> None:
    _, errors = check_candidate_input(_candidate(full_name="   ", biography="x" * 5001))
    assert set(errors) == {"full_name", "biography"}


def test_parsed_time_accepts_only_real_times() -> None:
    assert parsed_time("07:30") is not None
    assert parsed_time("24:00") is None
    assert parsed_time("7:30") is None
