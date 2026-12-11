"""Tests for Central Time DST validation, elections, ballots, voting, results, and demo seed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from typing import Any

import pytest
from django.core import mail
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from accounts.models import Account, AccountRole, AccountStatus, Address
from auditing.models import AuditAction, AuditEvent
from common.timezones import CENTRAL_TIME_ZONE, central_to_utc, utc_to_central
from elections.models import (
    Ballot,
    Candidate,
    Election,
    ElectionEligibility,
    ElectionPrecinct,
    ElectionStatus,
    EligibilitySnapshot,
    ManagerAssignment,
    Race,
    RaceApplicability,
)
from elections.services import (
    ElectionError,
    snapshot_started_elections,
    update_election_setup,
)
from geography.models import City, County, ElectoralConstituency, Precinct, State
from voting.models import ElectionParticipation, PrecinctDeclaration, PrecinctTally


def _make_geo() -> dict[str, Any]:
    state = State.objects.create(state_code="IA", state_name="Iowa")
    county = County.objects.create(state=state, county_name="Johnson")
    city = City.objects.create(county=county, city_name="Iowa City")
    ward1 = ElectoralConstituency.objects.create(city=city, constituency_name="Ward 1")
    ward2 = ElectoralConstituency.objects.create(city=city, constituency_name="Ward 2")
    p1 = Precinct.objects.create(city=city, constituency=ward1, precinct_name="North")
    p2 = Precinct.objects.create(city=city, constituency=ward2, precinct_name="South")
    return {"city": city, "ward1": ward1, "ward2": ward2, "p1": p1, "p2": p2}


def _make_user(
    email: str,
    role: str,
    *,
    precinct: Precinct | None = None,
    status: str = AccountStatus.APPROVED,
    city: City | None = None,
    zip_code: str | None = "52240",
    password: str = "password123",
) -> Account:
    user = Account.objects.create_user(
        email=email,
        password=password,
        name=email.split("@")[0].title(),
        role=role,
        account_status=status,
        precinct=precinct,
        must_change_password=False,
        is_active=True,
    )
    if city is not None and zip_code is not None:
        Address.objects.create(
            user=user,
            city=city,
            street="100 Main St",
            zip_code=zip_code,
            zip_plus4="0001",
            verified=True,
        )
    return user


def _make_election_with_races(
    admin: Account,
    precincts: list[Precinct],
    *,
    name: str = "City Election",
    start_offset_hours: int = 24,
    end_offset_hours: int = 48,
    status: str = ElectionStatus.SCHEDULED,
) -> tuple[Election, Race, Race, list[Candidate]]:
    now = timezone.now().replace(microsecond=0)
    election = Election.objects.create(
        name=name,
        start_date=now + timedelta(hours=start_offset_hours),
        end_date=now + timedelta(hours=end_offset_hours),
        election_status=status,
        created_by=admin,
    )
    for precinct in precincts:
        ElectionPrecinct.objects.create(election=election, precinct=precinct)

    r1 = Race.objects.create(
        election=election, name="Mayor", display_order=0, unopposed=False
    )
    c1 = Candidate.objects.create(race=r1, name="Alice", display_order=0)
    c2 = Candidate.objects.create(race=r1, name="Bob", display_order=1)

    r2 = Race.objects.create(
        election=election, name="Recorder", display_order=1, unopposed=True
    )
    c3 = Candidate.objects.create(race=r2, name="Carol", display_order=0)

    for precinct in precincts:
        RaceApplicability.objects.create(election=election, precinct=precinct, race=r1)
        RaceApplicability.objects.create(election=election, precinct=precinct, race=r2)

    return election, r1, r2, [c1, c2, c3]


# ---------------------------------------------------------------------------
# Central Time DST validation
# ---------------------------------------------------------------------------


def test_central_to_utc_rejects_dst_gap_and_fold() -> None:
    """Reject spring-forward skipped hour and fall-back repeated hour in Central Time."""
    with pytest.raises(ValueError, match="skipped hour"):
        central_to_utc(datetime(2026, 3, 8, 2, 30))

    with pytest.raises(ValueError, match="repeated hour"):
        central_to_utc(datetime(2026, 11, 1, 1, 30))

    winter_utc = central_to_utc(datetime(2026, 1, 15, 12, 0))
    assert winter_utc == datetime(2026, 1, 15, 18, 0, tzinfo=UTC)
    assert utc_to_central(winter_utc) == datetime(2026, 1, 15, 12, 0)

    summer_utc = central_to_utc(datetime(2026, 7, 15, 12, 0))
    assert summer_utc == datetime(2026, 7, 15, 17, 0, tzinfo=UTC)
    assert utc_to_central(summer_utc) == datetime(2026, 7, 15, 12, 0)


@pytest.mark.django_db
def test_election_and_ballot_reject_dst_ambiguous_or_missing_times(client: Client) -> None:
    """Election creation and ballot activation reject Central DST gap/fold timestamps."""
    geo = _make_geo()
    admin = _make_user("admin@test.local", AccountRole.ADMINISTRATOR)
    client.force_login(admin)

    res = client.post(
        "/elections/new",
        {
            "title": "Spring DST Election",
            "polling_date": "2027-03-14",
            "start_time": "02:30",
            "end_date": "2027-03-14",
            "end_time": "20:00",
            "time_zone": CENTRAL_TIME_ZONE,
            "precinct_ids": [str(geo["p1"].pk)],
            "races": "[]",
        },
    )
    assert res.status_code == 400
    assert "skipped hour" in res.content.decode()
    assert not Election.objects.filter(name="Spring DST Election").exists()

    election, _, _, _ = _make_election_with_races(
        admin,
        [geo["p1"]],
        start_offset_hours=24,
        end_offset_hours=72,
    )
    Ballot.objects.create(election=election, precinct=geo["p1"])
    election.start_date = datetime(2026, 10, 31, 0, 0, tzinfo=UTC)
    election.end_date = datetime(2026, 11, 2, 0, 0, tzinfo=UTC)
    election.save(update_fields=["start_date", "end_date"])

    act_res = client.post(
        "/ballots/activate",
        {
            "election_id": str(election.pk),
            "precinct_id": str(geo["p1"].pk),
            "action": "activate",
            "local_start": "2026-11-01T01:30",
            "local_end": "2026-11-01T18:00",
            "time_zone": CENTRAL_TIME_ZONE,
        },
    )
    assert act_res.status_code == 400
    assert "repeated hour" in act_res.content.decode()
    ballot = Ballot.objects.get(election=election, precinct=geo["p1"])
    assert ballot.activation_start is None


# ---------------------------------------------------------------------------
# Election + Race + Candidate + RaceApplicability CRUD & freeze guards
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_election_crud_unopposed_and_freeze_guards(client: Client) -> None:
    """Admin creates/edits/deletes elections, races, candidates; freeze blocks post-start edits."""
    geo = _make_geo()
    p1, p2 = geo["p1"], geo["p2"]
    admin = _make_user("admin@test.local", AccountRole.ADMINISTRATOR)
    pm = _make_user("pm@test.local", AccountRole.POLL_MANAGER, precinct=p1)

    client.force_login(pm)
    assert client.post("/elections/new", {"title": "Blocked"}).status_code == 403

    client.force_login(admin)
    assert client.get("/elections").status_code == 200
    assert client.get("/elections/new").status_code == 200

    future_day = utc_to_central(timezone.now() + timedelta(days=5)).date().isoformat()
    create_races = [
        {
            "race": {
                "race_title": "Mayor",
                "office_name": "Mayor",
                "term_length": "4",
                "constituency_id": str(geo["ward1"].pk),
                "display_order": 0,
                "precinct_ids": [str(p1.pk)],
            },
            "candidates": [
                {"full_name": "Solo Candidate", "party_affiliation": "Independent"}
            ],
        }
    ]
    res = client.post(
        "/elections/new",
        {
            "title": "Autumn Municipal",
            "polling_date": future_day,
            "start_time": "08:00",
            "end_date": future_day,
            "end_time": "20:00",
            "time_zone": CENTRAL_TIME_ZONE,
            "precinct_ids": [str(p1.pk), str(p2.pk)],
            "races": json.dumps(create_races),
        },
    )
    assert res.status_code == 302
    election = Election.objects.get(name="Autumn Municipal")
    race = Race.objects.get(election=election, name="Mayor")
    solo = Candidate.objects.get(race=race, name="Solo Candidate")
    assert race.unopposed is True
    assert list(
        RaceApplicability.objects.filter(race=race).values_list("precinct_id", flat=True)
    ) == [p1.pk]

    # Edit: add second candidate + second precinct -> unopposed becomes False
    edit_races = [
        {
            "existing_race_id": str(race.pk),
            "race": {
                "race_title": "Mayor",
                "office_name": "Mayor",
                "term_length": "4",
                "constituency_id": str(geo["ward1"].pk),
                "display_order": 0,
                "precinct_ids": [str(p1.pk), str(p2.pk)],
            },
            "candidates": [
                {"existing_candidate_id": str(solo.pk), "full_name": "Solo Candidate"},
                {"full_name": "Challenger One"},
            ],
        }
    ]
    edit_res = client.post(
        "/elections/edit",
        {
            "election_id": str(election.pk),
            "title": "Autumn Municipal Updated",
            "polling_date": future_day,
            "start_time": "09:00",
            "end_date": future_day,
            "end_time": "20:00",
            "time_zone": CENTRAL_TIME_ZONE,
            "precinct_ids": [str(p1.pk), str(p2.pk)],
            "races": json.dumps(edit_races),
        },
    )
    assert edit_res.status_code == 302
    election.refresh_from_db()
    race.refresh_from_db()
    assert election.name == "Autumn Municipal Updated"
    assert race.unopposed is False
    assert set(
        RaceApplicability.objects.filter(race=race).values_list("precinct_id", flat=True)
    ) == {p1.pk, p2.pk}

    # Delete challenger -> unopposed flips back to True
    challenger = Candidate.objects.get(race=race, name="Challenger One")
    del_cand_res = client.post(
        "/elections/delete",
        {"kind": "candidates", "record_id": str(challenger.pk)},
    )
    assert del_cand_res.status_code == 302
    race.refresh_from_db()
    assert race.unopposed is True
    assert not Candidate.objects.filter(pk=challenger.pk).exists()

    # Freeze guard: once election has started and a ballot is retained, editing is blocked
    Ballot.objects.create(election=election, precinct=p1)
    past_start = timezone.now().replace(microsecond=0) - timedelta(hours=1)
    Election.objects.filter(pk=election.pk).update(start_date=past_start)
    frozen_get = client.get(f"/elections/edit?election_id={election.pk}")
    assert frozen_get.status_code == 200
    assert "can no longer be edited" in frozen_get.content.decode().lower()

    frozen_post = client.post(
        "/elections/edit",
        {
            "election_id": str(election.pk),
            "title": "Should Fail",
            "polling_date": future_day,
            "start_time": "09:00",
            "end_date": future_day,
            "end_time": "20:00",
            "time_zone": CENTRAL_TIME_ZONE,
            "precinct_ids": [str(p1.pk), str(p2.pk)],
            "races": "[]",
        },
    )
    assert frozen_post.status_code == 409

    # Also verify service-level freeze when election_status is Scheduled + ballot retained + started
    Election.objects.filter(pk=election.pk).update(election_status=ElectionStatus.SCHEDULED)
    with pytest.raises(ElectionError) as exc_info:
        update_election_setup(
            admin,
            election.pk,
            {
                "title": "Blocked While Scheduled",
                "polling_date": future_day,
                "start_time": "09:00",
                "end_date": future_day,
                "end_time": "20:00",
                "time_zone": CENTRAL_TIME_ZONE,
                "precinct_ids": [str(p1.pk), str(p2.pk)],
            },
        )
    assert exc_info.value.status_code == 409

    # Deletion blocked when ballot retained / started; allowed on clean scheduled election
    blocked_del = client.post(
        "/elections/delete",
        {"kind": "elections", "record_id": str(election.pk)},
    )
    assert blocked_del.status_code == 409

    clean_election, clean_race, _, _ = _make_election_with_races(
        admin, [p1], name="Deletable Election", start_offset_hours=24, end_offset_hours=48
    )
    assert (
        client.post(
            "/elections/delete", {"kind": "races", "record_id": str(clean_race.pk)}
        ).status_code
        == 302
    )
    assert not Race.objects.filter(pk=clean_race.pk).exists()
    assert (
        client.post(
            "/elections/delete",
            {"kind": "elections", "record_id": str(clean_election.pk)},
        ).status_code
        == 302
    )
    assert not Election.objects.filter(pk=clean_election.pk).exists()


# ---------------------------------------------------------------------------
# Ballot generation & activation / deactivation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_ballot_generation_and_activation_with_manager_override(client: Client) -> None:
    """Admin generates ballots before start_date; Poll Manager activates via precinct or override."""
    geo = _make_geo()
    p1, p2 = geo["p1"], geo["p2"]
    admin = _make_user("admin@test.local", AccountRole.ADMINISTRATOR)
    pm1 = _make_user("pm1@test.local", AccountRole.POLL_MANAGER, precinct=p1)
    election, _, _, _ = _make_election_with_races(
        admin, [p1, p2], start_offset_hours=24, end_offset_hours=72
    )

    # Poll Manager cannot generate ballots
    client.force_login(pm1)
    assert (
        client.post(
            "/ballots/generate",
            {"election_id": str(election.pk), "precinct_id": str(p1.pk)},
        ).status_code
        == 403
    )

    # Admin generates ballots before start_date; duplicate fails with 409
    client.force_login(admin)
    gen_res = client.post(
        "/ballots/generate",
        {"election_id": str(election.pk), "precinct_id": str(p1.pk)},
    )
    assert gen_res.status_code == 302
    assert Ballot.objects.filter(election=election, precinct=p1).exists()
    assert (
        client.post(
            "/ballots/generate",
            {"election_id": str(election.pk), "precinct_id": str(p1.pk)},
        ).status_code
        == 409
    )

    # Generate p2 as well, then check generation is blocked after start_date
    assert (
        client.post(
            "/ballots/generate",
            {"election_id": str(election.pk), "precinct_id": str(p2.pk)},
        ).status_code
        == 302
    )
    Ballot.objects.filter(election=election, precinct=p2).delete()
    Election.objects.filter(pk=election.pk).update(
        start_date=timezone.now() - timedelta(hours=1)
    )
    assert (
        client.post(
            "/ballots/generate",
            {"election_id": str(election.pk), "precinct_id": str(p2.pk)},
        ).status_code
        == 409
    )

    # Restore future window + ballot p2 for activation checks
    election.start_date = timezone.now().replace(microsecond=0) + timedelta(hours=24)
    election.end_date = timezone.now().replace(microsecond=0) + timedelta(hours=72)
    election.save(update_fields=["start_date", "end_date"])
    Ballot.objects.create(election=election, precinct=p2)

    start_local = f"{utc_to_central(election.start_date + timedelta(hours=1)):%Y-%m-%dT%H:%M}"
    end_local = f"{utc_to_central(election.end_date - timedelta(hours=1)):%Y-%m-%dT%H:%M}"

    # Poll Manager activates assigned precinct p1, blocked on p2
    client.force_login(pm1)
    assert (
        client.post(
            "/ballots/activate",
            {
                "election_id": str(election.pk),
                "precinct_id": str(p2.pk),
                "action": "activate",
                "local_start": start_local,
                "local_end": end_local,
                "time_zone": CENTRAL_TIME_ZONE,
            },
        ).status_code
        == 403
    )

    act_p1 = client.post(
        "/ballots/activate",
        {
            "election_id": str(election.pk),
            "precinct_id": str(p1.pk),
            "action": "activate",
            "local_start": start_local,
            "local_end": end_local,
            "time_zone": CENTRAL_TIME_ZONE,
        },
    )
    assert act_p1.status_code == 302
    b1 = Ballot.objects.get(election=election, precinct=p1)
    assert b1.activation_start is not None and b1.activation_end is not None

    # Deactivation clears window
    deact_p1 = client.post(
        "/ballots/activate",
        {
            "election_id": str(election.pk),
            "precinct_id": str(p1.pk),
            "action": "deactivate",
        },
    )
    assert deact_p1.status_code == 302
    b1.refresh_from_db()
    assert b1.activation_start is None and b1.activation_end is None

    # ManagerAssignment overrides pm1 to p2 for this election
    ManagerAssignment.objects.create(election=election, precinct=p2, manager=pm1)
    assert (
        client.post(
            "/ballots/activate",
            {
                "election_id": str(election.pk),
                "precinct_id": str(p1.pk),
                "action": "activate",
                "local_start": start_local,
                "local_end": end_local,
                "time_zone": CENTRAL_TIME_ZONE,
            },
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/ballots/activate",
            {
                "election_id": str(election.pk),
                "precinct_id": str(p2.pk),
                "action": "activate",
                "local_start": start_local,
                "local_end": end_local,
                "time_zone": CENTRAL_TIME_ZONE,
            },
        ).status_code
        == 302
    )
    b2 = Ballot.objects.get(election=election, precinct=p2)
    assert b2.activation_start is not None


# ---------------------------------------------------------------------------
# Eligibility snapshot
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_snapshot_started_elections_locks_eligibility() -> None:
    """snapshot_started_elections captures eligible voters at start_date and freezes membership."""
    geo = _make_geo()
    p1, p2, city = geo["p1"], geo["p2"], geo["city"]
    admin = _make_user("admin@test.local", AccountRole.ADMINISTRATOR)

    v_eligible = _make_user("v1@test.local", AccountRole.VOTER, precinct=p1, city=city)
    _make_user(
        "pending@test.local",
        AccountRole.VOTER,
        precinct=p1,
        status=AccountStatus.PENDING,
        city=city,
    )
    _make_user("other_p@test.local", AccountRole.VOTER, precinct=p2, city=city)
    _make_user("no_zip@test.local", AccountRole.VOTER, precinct=p1, city=city, zip_code="")

    election, _, _, _ = _make_election_with_races(
        admin, [p1], start_offset_hours=2, end_offset_hours=24
    )
    assert snapshot_started_elections() == 0
    assert not EligibilitySnapshot.objects.filter(election=election).exists()

    # Move start_date into the past and snapshot
    Election.objects.filter(pk=election.pk).update(
        start_date=timezone.now() - timedelta(minutes=5)
    )
    assert snapshot_started_elections(actor_user_id=admin.pk) == 1
    snap = EligibilitySnapshot.objects.get(election=election)
    assert snap.voter_count == 1
    elig = ElectionEligibility.objects.get(election=election, user=v_eligible)
    assert elig.precinct_id == p1.pk
    assert elig.zip_at_start == "52240"

    # Subsequent voter registration or precinct move does not alter locked snapshot
    v_late = _make_user("late@test.local", AccountRole.VOTER, precinct=p1, city=city)
    v_eligible.precinct = p2
    v_eligible.save(update_fields=["precinct"])

    assert snapshot_started_elections() == 0
    assert list(
        ElectionEligibility.objects.filter(election=election).values_list("user_id", flat=True)
    ) == [v_eligible.pk]
    assert not ElectionEligibility.objects.filter(election=election, user=v_late).exists()


# ---------------------------------------------------------------------------
# Voting flow, abstain, double vote, append-only participation, secrecy
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_voter_voting_flow_secrecy_and_append_only(client: Client) -> None:
    """Full voter flow with candidate + abstain, change_choices, double-vote block, and secrecy."""
    geo = _make_geo()
    p1, city = geo["p1"], geo["city"]
    admin = _make_user("admin@test.local", AccountRole.ADMINISTRATOR)
    voter = _make_user("voter@test.local", AccountRole.VOTER, precinct=p1, city=city)
    other_voter = _make_user("other@test.local", AccountRole.VOTER, precinct=p1, city=city)

    election, r1, r2, [c1, c2, _c3] = _make_election_with_races(
        admin,
        [p1],
        start_offset_hours=-1,
        end_offset_hours=24,
        status=ElectionStatus.OPEN,
    )
    snapshot_started_elections()
    Ballot.objects.create(
        election=election,
        precinct=p1,
        activation_start=timezone.now() - timedelta(minutes=30),
        activation_end=timezone.now() + timedelta(hours=12),
    )

    client.force_login(voter)
    home_res = client.get("/vote")
    assert home_res.status_code == 200
    assert election.name in home_res.content.decode()

    ballot_res = client.get(f"/vote/ballot?election_id={election.pk}")
    assert ballot_res.status_code == 200
    body = ballot_res.content.decode()
    assert c1.name in body and c2.name in body

    # Missing race selection -> 400
    bad_review = client.post(
        "/vote/review",
        {"election_id": str(election.pk), f"race_{r1.pk}": str(c1.pk)},
    )
    assert bad_review.status_code == 400

    # Valid review with candidate + abstain
    review_res = client.post(
        "/vote/review",
        {
            "election_id": str(election.pk),
            f"race_{r1.pk}": str(c1.pk),
            f"race_{r2.pk}": "abstain",
        },
    )
    assert review_res.status_code == 200
    assert c1.name in review_res.content.decode()

    # change_choices=1 returns to ballot edit view with selections preserved
    change_res = client.post(
        "/vote/review",
        {
            "election_id": str(election.pk),
            f"race_{r1.pk}": str(c1.pk),
            f"race_{r2.pk}": "abstain",
            "change_choices": "1",
        },
    )
    assert change_res.status_code == 200
    assert "checked" in change_res.content.decode()

    # Cast vote
    cast_res = client.post(
        "/vote/cast",
        {
            "election_id": str(election.pk),
            f"race_{r1.pk}": str(c2.pk),
            f"race_{r2.pk}": "abstain",
        },
    )
    assert cast_res.status_code == 303
    assert cast_res["Location"] == "/vote/done"
    assert client.get("/vote/done").status_code == 200

    c1.refresh_from_db()
    c2.refresh_from_db()
    assert c1.vote_count == 0
    assert c2.vote_count == 1
    tally = PrecinctTally.objects.get(election=election, precinct=p1, candidate=c2)
    assert tally.vote_count == 1
    assert not PrecinctTally.objects.filter(election=election, precinct=p1, candidate__race=r2).exists()

    # Double-vote rejected
    assert (
        client.post(
            "/vote/cast",
            {
                "election_id": str(election.pk),
                f"race_{r1.pk}": str(c2.pk),
                f"race_{r2.pk}": "abstain",
            },
        ).status_code
        == 409
    )
    assert client.get(f"/vote/ballot?election_id={election.pk}").status_code == 409
    c2.refresh_from_db()
    assert c2.vote_count == 1

    # Append-only ElectionParticipation blocks update and delete
    part = ElectionParticipation.objects.get(election=election, user=voter)
    with pytest.raises(ValueError, match="append-only"):
        part.save()
    with pytest.raises(ValueError, match="append-only"):
        part.delete()
    with pytest.raises(ValueError, match="append-only"):
        ElectionParticipation.objects.filter(pk=part.pk).update(user=other_voter)
    with pytest.raises(ValueError, match="append-only"):
        ElectionParticipation.objects.filter(pk=part.pk).delete()
    with pytest.raises(ValueError, match="append-only"):
        ElectionParticipation.objects.update(user=other_voter)
    with pytest.raises(ValueError, match="append-only"):
        ElectionParticipation.objects.delete()

    # Ballot secrecy: no user/voter FK on PrecinctTally or Candidate, no choice FK on ElectionParticipation
    tally_fields = {f.name for f in PrecinctTally._meta.get_fields()}
    cand_fields = {f.name for f in Candidate._meta.get_fields()}
    part_fields = {f.name for f in ElectionParticipation._meta.get_fields()}
    assert not (tally_fields & {"user", "voter", "account"})
    assert not (cand_fields & {"user", "voter", "account"})
    assert not (part_fields & {"candidate", "race", "choice", "precinct_tally"})


# ---------------------------------------------------------------------------
# Precinct declaration & /results visibility
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_precinct_declaration_and_results_visibility(client: Client) -> None:
    """Precinct declarations transition Election -> Declared only when all precincts declare."""
    geo = _make_geo()
    p1, p2, city = geo["p1"], geo["p2"], geo["city"]
    admin = _make_user("admin@test.local", AccountRole.ADMINISTRATOR)
    pm1 = _make_user("pm1@test.local", AccountRole.POLL_MANAGER, precinct=p1)
    voter = _make_user("voter@test.local", AccountRole.VOTER, precinct=p1, city=city)

    election, _, _, [c1, c2, _] = _make_election_with_races(
        admin,
        [p1, p2],
        start_offset_hours=-4,
        end_offset_hours=2,
        status=ElectionStatus.OPEN,
    )
    snapshot_started_elections()
    Candidate.objects.filter(pk=c1.pk).update(vote_count=5)
    PrecinctTally.objects.create(election=election, precinct=p1, candidate=c1, vote_count=5)

    # Before end_date: cannot declare
    client.force_login(pm1)
    early_decl = client.post(
        "/results/declare",
        {"election_id": str(election.pk), "precinct_id": str(p1.pk), "confirmed": "yes"},
    )
    assert early_decl.status_code == 409

    # Move end_date to past
    Election.objects.filter(pk=election.pk).update(
        end_date=timezone.now() - timedelta(minutes=10),
        election_status=ElectionStatus.CLOSED,
    )

    # Missing confirmation -> 400
    assert (
        client.post(
            "/results/declare",
            {"election_id": str(election.pk), "precinct_id": str(p1.pk)},
        ).status_code
        == 400
    )

    # Poll Manager declares p1; election remains Closed and hidden from /results
    decl1 = client.post(
        "/results/declare",
        {"election_id": str(election.pk), "precinct_id": str(p1.pk), "confirmed": "yes"},
    )
    assert decl1.status_code == 303
    assert "notice=declared" in decl1["Location"]
    assert PrecinctDeclaration.objects.filter(election=election, precinct=p1).exists()
    election.refresh_from_db()
    assert election.election_status == ElectionStatus.CLOSED

    client.force_login(voter)
    assert election.name not in client.get("/results").content.decode()
    assert client.get(f"/results?election_id={election.pk}").status_code == 404

    # Admin declares remaining precinct p2 -> Election transitions to Declared
    client.force_login(admin)
    decl2 = client.post(
        "/results/declare",
        {"election_id": str(election.pk), "precinct_id": str(p2.pk), "confirmed": "yes"},
    )
    assert decl2.status_code == 303
    assert "notice=published" in decl2["Location"]
    election.refresh_from_db()
    assert election.election_status == ElectionStatus.DECLARED

    # Now /results lists and displays candidate vote counts
    client.force_login(voter)
    list_res = client.get("/results")
    assert list_res.status_code == 200
    assert election.name in list_res.content.decode()

    detail_res = client.get(f"/results?election_id={election.pk}")
    assert detail_res.status_code == 200
    assert c1.name in detail_res.content.decode()
    assert c2.name in detail_res.content.decode()

    # Guard: even if Declared, future end_date hides election from /results
    Election.objects.filter(pk=election.pk).update(
        end_date=timezone.now() + timedelta(hours=1)
    )
    assert election.name not in client.get("/results").content.decode()
    assert client.get(f"/results?election_id={election.pk}").status_code == 404


# ---------------------------------------------------------------------------
# Race results email release
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_race_results_release_emails_and_blocks_duplicate(client: Client) -> None:
    """Admin releases race results via email once after end_date; duplicate release blocked."""
    geo = _make_geo()
    p1, city = geo["p1"], geo["city"]
    admin = _make_user("admin@test.local", AccountRole.ADMINISTRATOR)
    v1 = _make_user("v1@test.local", AccountRole.VOTER, precinct=p1, city=city)
    v2 = _make_user("v2@test.local", AccountRole.VOTER, precinct=p1, city=city)

    election, race, _, [c1, c2, _] = _make_election_with_races(
        admin, [p1], start_offset_hours=-4, end_offset_hours=2, status=ElectionStatus.OPEN
    )
    snapshot_started_elections()
    Candidate.objects.filter(pk=c1.pk).update(vote_count=7)
    Candidate.objects.filter(pk=c2.pk).update(vote_count=3)

    client.force_login(admin)
    # Blocked before end_date
    assert (
        client.post("/elections/races/release", {"race_id": str(race.pk)}).status_code
        == 409
    )
    assert len(mail.outbox) == 0

    Election.objects.filter(pk=election.pk).update(
        end_date=timezone.now() - timedelta(minutes=5),
        election_status=ElectionStatus.CLOSED,
    )

    mail.outbox.clear()
    rel_res = client.post("/elections/races/release", {"race_id": str(race.pk)})
    assert rel_res.status_code == 302
    assert rel_res["Location"] == "/elections?notice=released"
    assert len(mail.outbox) == 2
    recipients = {msg.to[0] for msg in mail.outbox}
    assert recipients == {v1.email, v2.email}
    assert f"{c1.name}: 7 votes" in mail.outbox[0].body
    assert AuditEvent.objects.filter(
        action=AuditAction.RACE_RESULTS_RELEASED, table_name="race", row_id=race.pk
    ).exists()

    # Duplicate release blocked, no extra emails sent
    dup_res = client.post("/elections/races/release", {"race_id": str(race.pk)})
    assert dup_res.status_code == 409
    assert len(mail.outbox) == 2


# ---------------------------------------------------------------------------
# seed_demo smoke test
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_seed_demo_counts_and_key_logins(client: Client) -> None:
    """seed_demo populates expected counts on a clean DB and key demo accounts can log in."""
    call_command("seed_demo")

    assert State.objects.count() == 2
    assert County.objects.count() == 3
    assert City.objects.count() == 3
    assert Precinct.objects.count() == 5
    assert Election.objects.count() == 6
    assert Race.objects.count() == 11
    assert Candidate.objects.count() == 23
    assert Ballot.objects.count() == 11
    assert Account.objects.count() == 22

    assert (
        Election.objects.get(name="Iowa City Primary Election").election_status
        == ElectionStatus.DECLARED
    )
    assert (
        Election.objects.get(name="Johnson County Special Election").election_status
        == ElectionStatus.CLOSED
    )
    assert (
        Election.objects.get(name="Iowa City School Board Election").election_status
        == ElectionStatus.OPEN
    )
    assert (
        Election.objects.get(name="Iowa General Election").election_status
        == ElectionStatus.SCHEDULED
    )

    for email in ("admin@example.com", "manager@example.com", "voter@example.com"):
        login_res = client.post("/login", {"email": email, "password": "password"})
        assert login_res.status_code == 302
        assert login_res["Location"] == "/home"
        client.logout()
