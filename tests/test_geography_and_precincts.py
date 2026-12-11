"""Integration tests for geographic hierarchy, precincts, ZIP+4 coverage, and guards."""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from accounts.models import Account, AccountRole, AccountStatus, Address
from elections.models import Ballot, Election, ElectionPrecinct, Race
from geography.models import (
    City,
    County,
    ElectoralConstituency,
    Precinct,
    PrecinctProfile,
    PrecinctZipCoverage,
    State,
)
from geography.services import (
    GeographyError,
    PrecinctError,
    add_zip_coverage,
    create_city,
    create_constituency,
    create_county,
    create_precinct,
    create_state,
    delete_blocker,
    delete_city,
    delete_constituency,
    delete_county,
    delete_precinct,
    delete_state,
    parse_zip_range,
    require_unused_for_parent_change,
    update_city,
    update_constituency,
    update_county,
    update_precinct,
    update_state,
)

pytestmark = pytest.mark.django_db


def _make_account(
    email: str,
    *,
    role: str = AccountRole.VOTER,
    status: str = AccountStatus.APPROVED,
    name: str = "Test User",
    precinct: Precinct | None = None,
    must_change_password: bool = False,
) -> Account:
    return Account.objects.create_user(
        email=email,
        password="test-password-123",
        name=name,
        role=role,
        account_status=status,
        precinct=precinct,
        must_change_password=must_change_password,
    )


def _make_hierarchy(suffix: str = "1") -> dict[str, object]:
    state = State.objects.create(
        state_code=f"I{suffix}"[:2].upper(),
        state_name=f"Iowa {suffix}",
    )
    county = County.objects.create(state=state, county_name=f"Johnson {suffix}")
    city = City.objects.create(county=county, city_name=f"Iowa City {suffix}")
    constituency = ElectoralConstituency.objects.create(
        city=city, constituency_name=f"District {suffix}"
    )
    precinct = Precinct.objects.create(
        city=city, constituency=constituency, precinct_name=f"Precinct {suffix}"
    )
    return {
        "state": state,
        "county": county,
        "city": city,
        "constituency": constituency,
        "precinct": precinct,
    }


def _profile_payload(**overrides: str) -> dict[str, str]:
    data = {
        "polling_location": "City Hall Room 101",
        "office_name": "County Auditor",
        "office_phone": "(319) 555-0100",
        "office_email": "Auditor@Example.org",
        "office_mailing_address": "100 Main St, Iowa City, IA 52240",
    }
    data.update(overrides)
    return data


# ---------------------------------------------------------------------------
# RBAC
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("GET", "/geography"),
        ("GET", "/geography/new?level=state"),
        ("POST", "/geography/new"),
        ("GET", "/geography/edit?level=state&unit_id=1"),
        ("POST", "/geography/edit"),
        ("GET", "/geography/delete?level=state&unit_id=1"),
        ("POST", "/geography/delete"),
        ("GET", "/precincts"),
        ("GET", "/precincts/new"),
        ("POST", "/precincts/new"),
        ("GET", "/precincts/manage?precinct_id=1"),
        ("POST", "/precincts/profile"),
        ("POST", "/precincts/coverage/add"),
        ("POST", "/precincts/coverage/remove"),
        ("POST", "/precincts/manager/assign"),
        ("POST", "/precincts/manager/unassign"),
    ],
)
def test_non_admin_forbidden_on_geography_and_precinct_routes(
    client, method: str, url: str
) -> None:
    voter = _make_account("voter@example.com", role=AccountRole.VOTER)
    manager = _make_account("manager@example.com", role=AccountRole.POLL_MANAGER)
    pending_admin = _make_account(
        "pending@example.com",
        role=AccountRole.ADMINISTRATOR,
        status=AccountStatus.PENDING,
    )

    for account in (voter, manager, pending_admin):
        client.force_login(account)
        response = client.get(url) if method == "GET" else client.post(url, {})
        assert response.status_code == HTTPStatus.FORBIDDEN


def test_anonymous_user_redirected_to_login(client) -> None:
    response = client.get("/geography")
    assert response.status_code == HTTPStatus.FOUND
    assert response["Location"] == "/login_form.html"


# ---------------------------------------------------------------------------
# Geography CRUD via services & HTTP client
# ---------------------------------------------------------------------------


def test_geography_crud_via_services() -> None:
    admin = _make_account("admin@example.com", role=AccountRole.ADMINISTRATOR)
    aid = admin.user_id

    state = create_state("ia", "Iowa", actor_user_id=aid)
    assert state.state_code == "IA"
    state, changed = update_state(state.state_id, state_name="State of Iowa", actor_user_id=aid)
    assert changed is True
    assert state.state_name == "State of Iowa"

    county = create_county(state.state_id, "Johnson", actor_user_id=aid)
    county, changed = update_county(
        county.county_id, county_name="Johnson County", actor_user_id=aid
    )
    assert changed is True
    assert county.county_name == "Johnson County"

    city = create_city(county.county_id, "Iowa City", actor_user_id=aid)
    city, changed = update_city(city.city_id, city_name="Coralville", actor_user_id=aid)
    assert changed is True
    assert city.city_name == "Coralville"

    constituency = create_constituency(city.city_id, "District 1", actor_user_id=aid)
    constituency, changed = update_constituency(
        constituency.constituency_id, constituency_name="District A", actor_user_id=aid
    )
    assert changed is True
    assert constituency.constituency_name == "District A"

    precinct = create_precinct(
        city.city_id,
        "Precinct 1",
        constituency_id=constituency.constituency_id,
        actor_user_id=aid,
    )
    precinct, changed = update_precinct(
        precinct.precinct_id,
        precinct_name="Precinct Alpha",
        constituency_id=None,
        actor_user_id=aid,
    )
    assert changed is True
    assert precinct.precinct_name == "Precinct Alpha"
    assert precinct.constituency_id is None

    assert delete_precinct(precinct.precinct_id, actor_user_id=aid) == "Precinct Alpha"
    assert delete_constituency(constituency.constituency_id, actor_user_id=aid) == "District A"
    assert delete_city(city.city_id, actor_user_id=aid) == "Coralville"
    assert delete_county(county.county_id, actor_user_id=aid) == "Johnson County"
    assert delete_state(state.state_id, actor_user_id=aid) == "State of Iowa"


def test_geography_crud_via_http(client) -> None:
    admin = _make_account("admin@example.com", role=AccountRole.ADMINISTRATOR)
    client.force_login(admin)

    assert client.get("/geography?level=state").status_code == HTTPStatus.OK

    # Create top-down
    res = client.post(
        "/geography/new", {"level": "state", "code": "ia", "name": "Iowa"}
    )
    assert res.status_code == HTTPStatus.FOUND
    assert res["Location"] == "/geography?level=state"
    state = State.objects.get(state_code="IA")

    res = client.post(
        "/geography/new",
        {"level": "county", "parent_id": str(state.state_id), "name": "Polk"},
    )
    assert res.status_code == HTTPStatus.FOUND
    county = County.objects.get(state=state, county_name="Polk")

    res = client.post(
        "/geography/new",
        {"level": "city", "parent_id": str(county.county_id), "name": "Des Moines"},
    )
    assert res.status_code == HTTPStatus.FOUND
    city = City.objects.get(county=county, city_name="Des Moines")

    res = client.post(
        "/geography/new",
        {"level": "constituency", "parent_id": str(city.city_id), "name": "Ward 1"},
    )
    assert res.status_code == HTTPStatus.FOUND
    constituency = ElectoralConstituency.objects.get(city=city, constituency_name="Ward 1")

    res = client.post(
        "/geography/new",
        {
            "level": "precinct",
            "parent_id": str(city.city_id),
            "constituency_id": str(constituency.constituency_id),
            "name": "DM-01",
        },
    )
    assert res.status_code == HTTPStatus.FOUND
    precinct = Precinct.objects.get(city=city, precinct_name="DM-01")
    assert precinct.constituency_id == constituency.constituency_id

    # Edit each level
    assert (
        client.post(
            "/geography/edit",
            {
                "level": "precinct",
                "unit_id": str(precinct.precinct_id),
                "parent_id": str(city.city_id),
                "constituency_id": "",
                "name": "DM-01A",
            },
        ).status_code
        == HTTPStatus.FOUND
    )
    precinct.refresh_from_db()
    assert precinct.precinct_name == "DM-01A"
    assert precinct.constituency_id is None

    assert (
        client.post(
            "/geography/edit",
            {
                "level": "constituency",
                "unit_id": str(constituency.constituency_id),
                "parent_id": str(city.city_id),
                "name": "Ward 1A",
            },
        ).status_code
        == HTTPStatus.FOUND
    )
    assert (
        client.post(
            "/geography/edit",
            {
                "level": "city",
                "unit_id": str(city.city_id),
                "parent_id": str(county.county_id),
                "name": "West Des Moines",
            },
        ).status_code
        == HTTPStatus.FOUND
    )
    assert (
        client.post(
            "/geography/edit",
            {
                "level": "county",
                "unit_id": str(county.county_id),
                "parent_id": str(state.state_id),
                "name": "Polk County",
            },
        ).status_code
        == HTTPStatus.FOUND
    )
    assert (
        client.post(
            "/geography/edit",
            {
                "level": "state",
                "unit_id": str(state.state_id),
                "code": "IA",
                "name": "Iowa State",
            },
        ).status_code
        == HTTPStatus.FOUND
    )

    # Delete bottom-up
    for level, unit_id in [
        ("precinct", precinct.precinct_id),
        ("constituency", constituency.constituency_id),
        ("city", city.city_id),
        ("county", county.county_id),
        ("state", state.state_id),
    ]:
        res = client.post(
            "/geography/delete", {"level": level, "unit_id": str(unit_id)}
        )
        assert res.status_code == HTTPStatus.FOUND
        assert res["Location"] == f"/geography?level={level}"

    assert State.objects.count() == 0


# ---------------------------------------------------------------------------
# Same-city constituency constraint
# ---------------------------------------------------------------------------


def test_same_city_constituency_constraint_on_model_service_and_http(client) -> None:
    admin = _make_account("admin@example.com", role=AccountRole.ADMINISTRATOR)
    data1 = _make_hierarchy("A")
    city_a: City = data1["city"]  # type: ignore[assignment]
    precinct_a: Precinct = data1["precinct"]  # type: ignore[assignment]

    city_b = City.objects.create(
        county=data1["county"], city_name="Cedar Rapids"  # type: ignore[arg-type]
    )
    const_b = ElectoralConstituency.objects.create(
        city=city_b, constituency_name="CR District 1"
    )

    # Model clean() rejects cross-city constituency
    bad_precinct = Precinct(
        city=city_a, constituency=const_b, precinct_name="Cross-City"
    )
    with pytest.raises(ValidationError) as exc_info:
        bad_precinct.clean()
    assert "constituency" in exc_info.value.message_dict

    # Service create_precinct rejects cross-city constituency
    with pytest.raises(GeographyError) as svc_exc:
        create_precinct(
            city_a.city_id,
            "Cross-City",
            constituency_id=const_b.constituency_id,
            actor_user_id=admin.user_id,
        )
    assert "constituency_id" in svc_exc.value.errors

    # Service update_precinct rejects cross-city constituency
    with pytest.raises(GeographyError) as upd_exc:
        update_precinct(
            precinct_a.precinct_id,
            constituency_id=const_b.constituency_id,
            actor_user_id=admin.user_id,
        )
    assert "constituency_id" in upd_exc.value.errors

    # HTTP edit rejects cross-city constituency
    client.force_login(admin)
    res = client.post(
        "/geography/edit",
        {
            "level": "precinct",
            "unit_id": str(precinct_a.precinct_id),
            "parent_id": str(city_a.city_id),
            "constituency_id": str(const_b.constituency_id),
            "name": precinct_a.precinct_name,
        },
    )
    assert res.status_code == HTTPStatus.BAD_REQUEST
    precinct_a.refresh_from_db()
    assert precinct_a.constituency_id != const_b.constituency_id


# ---------------------------------------------------------------------------
# Parent-move dependency guard
# ---------------------------------------------------------------------------


def test_parent_move_dependency_guard_blocks_used_and_allows_unused(client) -> None:
    admin = _make_account("admin@example.com", role=AccountRole.ADMINISTRATOR)
    state_1 = State.objects.create(state_code="IA", state_name="Iowa")
    state_2 = State.objects.create(state_code="IL", state_name="Illinois")
    county = County.objects.create(state=state_1, county_name="Scott")
    city = City.objects.create(county=county, city_name="Davenport")
    other_county = County.objects.create(state=state_2, county_name="Rock Island")
    other_city = City.objects.create(county=other_county, city_name="Moline")
    constituency = ElectoralConstituency.objects.create(
        city=city, constituency_name="Ward 1"
    )
    precinct = Precinct.objects.create(
        city=city, constituency=constituency, precinct_name="P-1"
    )
    voter = _make_account("voter@example.com", precinct=precinct)

    # Direct guard + service block when child/referencing record exists
    with pytest.raises(GeographyError) as exc:
        require_unused_for_parent_change("county", county)
    assert exc.value.status_code == HTTPStatus.CONFLICT

    with pytest.raises(GeographyError) as county_exc:
        update_county(county.county_id, state_id=state_2.state_id, actor_user_id=admin.user_id)
    assert county_exc.value.status_code == HTTPStatus.CONFLICT

    with pytest.raises(GeographyError) as city_exc:
        update_city(city.city_id, county_id=other_county.county_id, actor_user_id=admin.user_id)
    assert city_exc.value.status_code == HTTPStatus.CONFLICT

    with pytest.raises(GeographyError) as const_exc:
        update_constituency(
            constituency.constituency_id, city_id=other_city.city_id, actor_user_id=admin.user_id
        )
    assert const_exc.value.status_code == HTTPStatus.CONFLICT

    with pytest.raises(GeographyError) as prec_exc:
        update_precinct(
            precinct.precinct_id, city_id=other_city.city_id, actor_user_id=admin.user_id
        )
    assert prec_exc.value.status_code == HTTPStatus.CONFLICT

    # HTTP edit also returns 409 Conflict when blocked
    client.force_login(admin)
    res = client.post(
        "/geography/edit",
        {
            "level": "county",
            "unit_id": str(county.county_id),
            "parent_id": str(state_2.state_id),
            "name": county.county_name,
        },
    )
    assert res.status_code == HTTPStatus.CONFLICT

    # Clear voter -> precinct can move once constituency is cleared
    voter.precinct = None
    voter.save(update_fields=["precinct"])
    update_precinct(
        precinct.precinct_id,
        city_id=other_city.city_id,
        constituency_id=None,
        actor_user_id=admin.user_id,
    )
    precinct.refresh_from_db()
    assert precinct.city_id == other_city.city_id

    # Constituency is now unused -> can move to other_city
    update_constituency(
        constituency.constituency_id, city_id=other_city.city_id, actor_user_id=admin.user_id
    )
    constituency.refresh_from_db()
    assert constituency.city_id == other_city.city_id

    # City is now unused -> can move to other_county
    update_city(city.city_id, county_id=other_county.county_id, actor_user_id=admin.user_id)
    city.refresh_from_db()
    assert city.county_id == other_county.county_id

    # County is now unused -> can move to state_2
    update_county(county.county_id, state_id=state_2.state_id, actor_user_id=admin.user_id)
    county.refresh_from_db()
    assert county.state_id == state_2.state_id


# ---------------------------------------------------------------------------
# Bottom-up delete guard
# ---------------------------------------------------------------------------


def test_bottom_up_delete_guard_blocks_until_children_removed(client) -> None:
    admin = _make_account("admin@example.com", role=AccountRole.ADMINISTRATOR)
    data = _make_hierarchy("D")
    state: State = data["state"]  # type: ignore[assignment]
    county: County = data["county"]  # type: ignore[assignment]
    city: City = data["city"]  # type: ignore[assignment]
    constituency: ElectoralConstituency = data["constituency"]  # type: ignore[assignment]
    precinct: Precinct = data["precinct"]  # type: ignore[assignment]

    voter = _make_account("voter@example.com", precinct=precinct)
    Address.objects.create(
        user=voter, city=city, street="10 Main", zip_code="52242", zip_plus4="0001"
    )
    now = timezone.now()
    election = Election.objects.create(
        name="City General",
        start_date=now + timedelta(days=5),
        end_date=now + timedelta(days=6),
    )
    ep = ElectionPrecinct.objects.create(election=election, precinct=precinct)
    ballot = Ballot.objects.create(election=election, precinct=precinct)
    race = Race.objects.create(
        election=election, name="Council", constituency=constituency
    )

    assert delete_blocker("state", state.state_id) is not None
    assert delete_blocker("county", county.county_id) is not None
    assert delete_blocker("city", city.city_id) is not None
    assert delete_blocker("constituency", constituency.constituency_id) is not None
    assert delete_blocker("precinct", precinct.precinct_id) is not None

    client.force_login(admin)
    for level, unit_id in [
        ("state", state.state_id),
        ("county", county.county_id),
        ("city", city.city_id),
        ("constituency", constituency.constituency_id),
        ("precinct", precinct.precinct_id),
    ]:
        res = client.post(
            "/geography/delete", {"level": level, "unit_id": str(unit_id)}
        )
        assert res.status_code == HTTPStatus.CONFLICT

    # Remove precinct blockers and delete precinct
    ballot.delete()
    ep.delete()
    voter.precinct = None
    voter.save(update_fields=["precinct"])
    assert delete_blocker("precinct", precinct.precinct_id) is None
    delete_precinct(precinct.precinct_id, actor_user_id=admin.user_id)

    # Remove constituency blocker (race) and delete constituency
    assert delete_blocker("constituency", constituency.constituency_id) is not None
    race.delete()
    assert delete_blocker("constituency", constituency.constituency_id) is None
    delete_constituency(constituency.constituency_id, actor_user_id=admin.user_id)

    # Remove city blocker (address) and delete city -> county -> state
    assert delete_blocker("city", city.city_id) is not None
    Address.objects.filter(user=voter).delete()
    assert delete_blocker("city", city.city_id) is None
    delete_city(city.city_id, actor_user_id=admin.user_id)

    assert delete_blocker("county", county.county_id) is None
    delete_county(county.county_id, actor_user_id=admin.user_id)

    assert delete_blocker("state", state.state_id) is None
    delete_state(state.state_id, actor_user_id=admin.user_id)


# ---------------------------------------------------------------------------
# Precinct routes: /precincts, /precincts/new, /precincts/manage, /precincts/profile
# ---------------------------------------------------------------------------


def test_precincts_redirects_to_geography_tab(client) -> None:
    admin = _make_account("admin@example.com", role=AccountRole.ADMINISTRATOR)
    client.force_login(admin)
    res = client.get("/precincts")
    assert res.status_code == HTTPStatus.FOUND
    assert res["Location"] == "/geography?level=precinct"


def test_precinct_new_manage_and_profile_save(client) -> None:
    admin = _make_account("admin@example.com", role=AccountRole.ADMINISTRATOR)
    data = _make_hierarchy("P")
    city: City = data["city"]  # type: ignore[assignment]
    client.force_login(admin)

    assert client.get(f"/precincts/new?city_id={city.city_id}").status_code == HTTPStatus.OK

    res = client.post(
        "/precincts/new",
        {
            "city_id": str(city.city_id),
            "precinct_name": "Eastside",
            **_profile_payload(),
        },
    )
    assert res.status_code == HTTPStatus.FOUND
    created = Precinct.objects.get(city=city, precinct_name="Eastside")
    assert res["Location"] == f"/precincts/manage?precinct_id={created.precinct_id}"

    profile = PrecinctProfile.objects.get(precinct=created)
    assert profile.polling_location == "City Hall Room 101"
    assert profile.office_phone == "3195550100"
    assert profile.office_email == "auditor@example.org"

    assert (
        client.get(f"/precincts/manage?precinct_id={created.precinct_id}").status_code
        == HTTPStatus.OK
    )
    assert client.get("/precincts/manage?precinct_id=999999").status_code == HTTPStatus.NOT_FOUND

    # Update profile
    res = client.post(
        "/precincts/profile",
        {
            "precinct_id": str(created.precinct_id),
            **_profile_payload(
                polling_location="Library Annex",
                office_phone="319-555-0199",
                office_email="elections@example.org",
            ),
        },
    )
    assert res.status_code == HTTPStatus.FOUND
    assert res["Location"] == f"/precincts/manage?precinct_id={created.precinct_id}"
    profile.refresh_from_db()
    assert profile.polling_location == "Library Annex"
    assert profile.office_phone == "3195550199"
    assert profile.office_email == "elections@example.org"

    # Invalid phone/email returns 400
    bad = client.post(
        "/precincts/profile",
        {
            "precinct_id": str(created.precinct_id),
            **_profile_payload(office_phone="123", office_email="bad"),
        },
    )
    assert bad.status_code == HTTPStatus.BAD_REQUEST


# ---------------------------------------------------------------------------
# ZIP+4 coverage, overlap rejection (409), and voter auto-reassignment
# ---------------------------------------------------------------------------


def test_zip_coverage_add_remove_overlap_and_voter_reassignment(client) -> None:
    admin = _make_account("admin@example.com", role=AccountRole.ADMINISTRATOR)
    data = _make_hierarchy("Z")
    city: City = data["city"]  # type: ignore[assignment]
    precinct_1: Precinct = data["precinct"]  # type: ignore[assignment]
    precinct_2 = Precinct.objects.create(city=city, precinct_name="Precinct Z2")

    voter_in_1 = _make_account("v1@example.com", role=AccountRole.VOTER)
    Address.objects.create(
        user=voter_in_1, city=city, street="1 A St", zip_code="52242", zip_plus4="0005"
    )
    voter_in_2 = _make_account("v2@example.com", role=AccountRole.VOTER)
    Address.objects.create(
        user=voter_in_2, city=city, street="2 A St", zip_code="52242", zip_plus4="0010"
    )
    voter_outside = _make_account("v3@example.com", role=AccountRole.VOTER)
    Address.objects.create(
        user=voter_outside, city=city, street="3 A St", zip_code="52242", zip_plus4="0099"
    )
    poll_manager = _make_account("pm@example.com", role=AccountRole.POLL_MANAGER)
    Address.objects.create(
        user=poll_manager, city=city, street="4 A St", zip_code="52242", zip_plus4="0005"
    )

    client.force_login(admin)

    # Add coverage range 52242-0001..0010 to precinct_1
    res = client.post(
        "/precincts/coverage/add",
        {
            "precinct_id": str(precinct_1.precinct_id),
            "zip_start": "52242-0001",
            "zip_end": "0010",
        },
    )
    assert res.status_code == HTTPStatus.FOUND
    assert res["Location"] == f"/precincts/manage?precinct_id={precinct_1.precinct_id}"
    assert PrecinctZipCoverage.objects.filter(precinct=precinct_1).count() == 10

    voter_in_1.refresh_from_db()
    voter_in_2.refresh_from_db()
    voter_outside.refresh_from_db()
    poll_manager.refresh_from_db()
    assert voter_in_1.precinct_id == precinct_1.precinct_id
    assert voter_in_2.precinct_id == precinct_1.precinct_id
    assert voter_outside.precinct_id is None
    assert poll_manager.precinct_id is None

    # Overlapping range on precinct_2 returns 409 Conflict
    overlap = client.post(
        "/precincts/coverage/add",
        {
            "precinct_id": str(precinct_2.precinct_id),
            "zip_start": "52242-0005",
            "zip_end": "0015",
        },
    )
    assert overlap.status_code == HTTPStatus.CONFLICT
    assert PrecinctZipCoverage.objects.filter(precinct=precinct_2).count() == 0
    voter_in_1.refresh_from_db()
    assert voter_in_1.precinct_id == precinct_1.precinct_id

    # Remove partial range 52242-0001..0005 -> unassigns voter_in_1 only
    res = client.post(
        "/precincts/coverage/remove",
        {
            "precinct_id": str(precinct_1.precinct_id),
            "zip_start": "52242-0001",
            "zip_end": "0005",
        },
    )
    assert res.status_code == HTTPStatus.FOUND
    assert PrecinctZipCoverage.objects.filter(precinct=precinct_1).count() == 5

    voter_in_1.refresh_from_db()
    voter_in_2.refresh_from_db()
    assert voter_in_1.precinct_id is None
    assert voter_in_2.precinct_id == precinct_1.precinct_id


# ---------------------------------------------------------------------------
# Poll Manager assignment / unassignment
# ---------------------------------------------------------------------------


def test_poll_manager_assign_move_and_unassign(client) -> None:
    admin = _make_account("admin@example.com", role=AccountRole.ADMINISTRATOR)
    data = _make_hierarchy("M")
    city: City = data["city"]  # type: ignore[assignment]
    precinct_1: Precinct = data["precinct"]  # type: ignore[assignment]
    precinct_2 = Precinct.objects.create(city=city, precinct_name="Precinct M2")

    manager = _make_account("pm@example.com", role=AccountRole.POLL_MANAGER, name="Pat")
    voter = _make_account("v@example.com", role=AccountRole.VOTER, name="Val")

    client.force_login(admin)

    # Assigning a non-Poll Manager fails with 400
    bad = client.post(
        "/precincts/manager/assign",
        {"precinct_id": str(precinct_1.precinct_id), "manager_id": str(voter.user_id)},
    )
    assert bad.status_code == HTTPStatus.BAD_REQUEST

    # Assign Poll Manager to precinct_1
    res = client.post(
        "/precincts/manager/assign",
        {"precinct_id": str(precinct_1.precinct_id), "manager_id": str(manager.user_id)},
    )
    assert res.status_code == HTTPStatus.FOUND
    manager.refresh_from_db()
    assert manager.precinct_id == precinct_1.precinct_id

    # Assigning to precinct_2 moves Poll Manager
    res = client.post(
        "/precincts/manager/assign",
        {"precinct_id": str(precinct_2.precinct_id), "manager_id": str(manager.user_id)},
    )
    assert res.status_code == HTTPStatus.FOUND
    manager.refresh_from_db()
    assert manager.precinct_id == precinct_2.precinct_id

    # Unassigning from wrong precinct returns 404
    wrong = client.post(
        "/precincts/manager/unassign",
        {"precinct_id": str(precinct_1.precinct_id), "manager_id": str(manager.user_id)},
    )
    assert wrong.status_code == HTTPStatus.NOT_FOUND

    # Unassign from precinct_2
    res = client.post(
        "/precincts/manager/unassign",
        {"precinct_id": str(precinct_2.precinct_id), "manager_id": str(manager.user_id)},
    )
    assert res.status_code == HTTPStatus.FOUND
    manager.refresh_from_db()
    assert manager.precinct_id is None


# ---------------------------------------------------------------------------
# Freeze guard during underway participating election
# ---------------------------------------------------------------------------


def test_freeze_guard_blocks_coverage_and_constituency_during_underway_election(
    client,
) -> None:
    admin = _make_account("admin@example.com", role=AccountRole.ADMINISTRATOR)
    data = _make_hierarchy("F")
    city: City = data["city"]  # type: ignore[assignment]
    const_1: ElectoralConstituency = data["constituency"]  # type: ignore[assignment]
    const_2 = ElectoralConstituency.objects.create(
        city=city, constituency_name="District F2"
    )
    precinct: Precinct = data["precinct"]  # type: ignore[assignment]

    # Seed initial coverage before election starts
    add_zip_coverage(
        precinct.precinct_id,
        parse_zip_range("52242-0001", "0003"),
        actor_user_id=admin.user_id,
    )

    now = timezone.now()
    underway = Election.objects.create(
        name="Underway Election",
        start_date=now - timedelta(hours=1),
        end_date=now + timedelta(hours=1),
    )
    ElectionPrecinct.objects.create(election=underway, precinct=precinct)

    client.force_login(admin)

    # Coverage add blocked (409)
    res_add = client.post(
        "/precincts/coverage/add",
        {
            "precinct_id": str(precinct.precinct_id),
            "zip_start": "52242-0010",
            "zip_end": "0012",
        },
    )
    assert res_add.status_code == HTTPStatus.CONFLICT
    assert PrecinctZipCoverage.objects.filter(precinct=precinct).count() == 3

    # Coverage remove blocked (409)
    res_remove = client.post(
        "/precincts/coverage/remove",
        {
            "precinct_id": str(precinct.precinct_id),
            "zip_start": "52242-0001",
            "zip_end": "0003",
        },
    )
    assert res_remove.status_code == HTTPStatus.CONFLICT
    assert PrecinctZipCoverage.objects.filter(precinct=precinct).count() == 3

    # Constituency change blocked (409)
    res_const = client.post(
        "/geography/edit",
        {
            "level": "precinct",
            "unit_id": str(precinct.precinct_id),
            "parent_id": str(city.city_id),
            "constituency_id": str(const_2.constituency_id),
            "name": precinct.precinct_name,
        },
    )
    assert res_const.status_code == HTTPStatus.CONFLICT
    precinct.refresh_from_db()
    assert precinct.constituency_id == const_1.constituency_id

    # Once election has ended (end_date <= now), changes are allowed again
    underway.end_date = now - timedelta(seconds=1)
    underway.save(update_fields=["end_date"])

    res_add_after = client.post(
        "/precincts/coverage/add",
        {
            "precinct_id": str(precinct.precinct_id),
            "zip_start": "52242-0010",
            "zip_end": "0012",
        },
    )
    assert res_add_after.status_code == HTTPStatus.FOUND
    assert PrecinctZipCoverage.objects.filter(precinct=precinct).count() == 6

    res_const_after = client.post(
        "/geography/edit",
        {
            "level": "precinct",
            "unit_id": str(precinct.precinct_id),
            "parent_id": str(city.city_id),
            "constituency_id": str(const_2.constituency_id),
            "name": precinct.precinct_name,
        },
    )
    assert res_const_after.status_code == HTTPStatus.FOUND
    precinct.refresh_from_db()
    assert precinct.constituency_id == const_2.constituency_id


def test_scheduled_election_does_not_freeze_precinct() -> None:
    admin = _make_account("admin@example.com", role=AccountRole.ADMINISTRATOR)
    data = _make_hierarchy("S")
    city: City = data["city"]  # type: ignore[assignment]
    const_2 = ElectoralConstituency.objects.create(
        city=city, constituency_name="District S2"
    )
    precinct: Precinct = data["precinct"]  # type: ignore[assignment]

    now = timezone.now()
    scheduled = Election.objects.create(
        name="Future Election",
        start_date=now + timedelta(days=2),
        end_date=now + timedelta(days=3),
    )
    ElectionPrecinct.objects.create(election=scheduled, precinct=precinct)

    added = add_zip_coverage(
        precinct.precinct_id,
        parse_zip_range("52242-0020", "0021"),
        actor_user_id=admin.user_id,
    )
    assert added == 2

    updated, changed = update_precinct(
        precinct.precinct_id,
        constituency_id=const_2.constituency_id,
        actor_user_id=admin.user_id,
    )
    assert changed is True
    assert updated.constituency_id == const_2.constituency_id
