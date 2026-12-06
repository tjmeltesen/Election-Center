"""S3 UC01: manage precincts and voter eligibility, against MySQL."""

from http import HTTPStatus

import pytest
from sqlalchemy import text

from models.dbservice import DBService
from models.elections.election_eligibility import ElectionEligibility
from models.precincts import (
    PrecinctConstituency,
    PrecinctError,
    PrecinctProfile,
    ZipCoverage,
    assign_manager,
    assign_voter,
    is_eligible,
    parse_zip_range,
    precinct_managers,
    snapshot_started,
    unassign_manager,
)
from models.precincts.zip_codes import ZipRange, compress
from models.users.address import Address
from support.s3 import (
    PASSWORD,
    PROFILE,
    PAST,
    UNDERWAY,
    FUTURE,
    World,
    add_election,
    audit_actions,
    get,
    post,
    precinct_of,
    world,
)

__all__ = ["world"]


def cover(world: World, precinct_id: int, start: str, end: str = "") -> int:
    return ZipCoverage.add(
        precinct_id, parse_zip_range(start, end), actor_user_id=world.admin.user_id
    )


# ---------------------------------------------------------------- ZIP+4 input


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ("52242-0001", "", ZipRange("52242", "0001", "0001")),
        ("522420001", "0100", ZipRange("52242", "0001", "0100")),
        (" 52242-0001 ", "52242-0003", ZipRange("52242", "0001", "0003")),
    ],
)
def test_zip_plus4_codes_and_ranges_parse(
    start: str, end: str, expected: ZipRange
) -> None:
    assert parse_zip_range(start, end) == expected


@pytest.mark.parametrize(
    ("start", "end", "field"),
    [
        ("52242", "", "zip_start"),
        ("5224-00001", "", "zip_start"),
        ("abcde-0001", "", "zip_start"),
        ("52242-0005", "0001", "zip_end"),
        ("52242-0005", "52245-0009", "zip_end"),
        ("52242-0005", "12", "zip_end"),
    ],
)
def test_malformed_zip_plus4_names_the_field(start: str, end: str, field: str) -> None:
    with pytest.raises(PrecinctError) as caught:
        parse_zip_range(start, end)
    assert set(caught.value.errors) == {field}


def test_covered_codes_display_as_compact_ranges() -> None:
    pairs = [("52242", "0003"), ("52242", "0001"), ("52242", "0002"), ("52245", "0002")]
    assert [str(r) for r in compress(pairs)] == ["52242-0001 to 0003", "52245-0002"]


# ------------------------------------------------------------ precinct details


def test_missing_profile_fields_are_reported_and_nothing_is_saved(
    world: World,
) -> None:
    with pytest.raises(PrecinctError) as caught:
        PrecinctProfile.save(
            1,
            actor_user_id=world.admin.user_id,
            **{**PROFILE, "polling_location": " ", "office_email": "nope"},
        )
    assert set(caught.value.errors) == {"polling_location", "office_email"}
    assert PrecinctProfile.get_by_precinct(1) is None
    assert audit_actions() == []


def test_profile_normalizes_contact_and_audits_changed_fields(world: World) -> None:
    assert PrecinctProfile.save(1, actor_user_id=world.admin.user_id, **PROFILE)
    stored = PrecinctProfile.get_by_precinct(1)
    assert stored is not None
    assert stored.office_phone == "3195550100"
    assert stored.office_email == "elections@example.test"
    assert not PrecinctProfile.save(1, actor_user_id=world.admin.user_id, **PROFILE)
    assert PrecinctProfile.save(
        1,
        actor_user_id=world.admin.user_id,
        **{**PROFILE, "office_name": "New Office"},
    )
    summaries = (
        DBService.execute(
            text("SELECT redacted_change_summary FROM audit_event ORDER BY audit_id")
        )
        .scalars()
        .all()
    )
    assert summaries[-1] == "changed: office_name"


def test_create_precinct_over_http_saves_precinct_and_profile(world: World) -> None:
    status, headers, _ = post(
        "/precincts/new",
        world.admin,
        "/precincts",
        city_id="1",
        precinct_name="East",
        **PROFILE,
    )
    assert status == HTTPStatus.SEE_OTHER
    assert headers["Location"].startswith("/precincts/manage?precinct_id=")
    precinct_id = int(headers["Location"].split("=")[1].split("&")[0])
    assert PrecinctProfile.get_by_precinct(precinct_id) is not None
    assert audit_actions() == ["geography_created", "precinct_profile_saved"]


def test_create_precinct_with_missing_contact_saves_nothing(world: World) -> None:
    status, _, body = post(
        "/precincts/new",
        world.admin,
        "/precincts",
        city_id="1",
        precinct_name="East",
        **{**PROFILE, "office_phone": ""},
    )
    assert status == HTTPStatus.BAD_REQUEST
    assert "Nothing was saved" in body
    count = DBService.execute(text("SELECT COUNT(*) FROM precinct")).scalar_one()
    assert count == 2


def test_duplicate_precinct_name_is_rejected_atomically(world: World) -> None:
    status, _, body = post(
        "/precincts/new",
        world.admin,
        "/precincts",
        city_id="1",
        precinct_name="North",
        **PROFILE,
    )
    assert status == HTTPStatus.CONFLICT
    assert "already exists" in body
    assert (
        DBService.execute(text("SELECT COUNT(*) FROM precinct_profile")).scalar_one()
        == 0
    )


# ---------------------------------------------------------------- coverage


def test_coverage_assigns_covered_voters_and_flags_the_rest(world: World) -> None:
    assert cover(world, 1, "52242-0001", "0010") == 10
    assert precinct_of(world.voter.user_id) == 1
    assert precinct_of(world.neighbor.user_id) is None  # UC01-A3
    assert ZipCoverage.covering_precinct("52242", "0005") == 1
    assert audit_actions() == ["precinct_coverage_added", "voter_precinct_assigned"]


def test_overlapping_coverage_is_rejected_naming_the_other_precinct(
    world: World,
) -> None:
    cover(world, 1, "52242-0001", "0010")
    with pytest.raises(PrecinctError, match="North") as caught:
        cover(world, 2, "52242-0008", "0060")
    assert caught.value.status == HTTPStatus.CONFLICT
    # Nothing from the rejected range was saved, including uncontested codes.
    assert ZipCoverage.count_for(2) == 0
    assert precinct_of(world.neighbor.user_id) is None


def test_overlap_over_http_reports_conflict(world: World) -> None:
    cover(world, 1, "52242-0001")
    status, _, body = post(
        "/precincts/coverage/add",
        world.admin,
        "/precincts",
        precinct_id="2",
        zip_start="52242-0001",
    )
    assert status == HTTPStatus.CONFLICT
    assert "Already covered by another precinct: North" in body


def test_recovering_owned_codes_is_idempotent(world: World) -> None:
    cover(world, 1, "52242-0001", "0010")
    assert cover(world, 1, "52242-0005", "0012") == 2
    assert [str(r) for r in ZipCoverage.ranges_for(1)] == ["52242-0001 to 0012"]


def test_removing_coverage_unassigns_voters(world: World) -> None:
    cover(world, 1, "52242-0001", "0010")
    ZipCoverage.remove(
        1, parse_zip_range("52242-0005"), actor_user_id=world.admin.user_id
    )
    assert precinct_of(world.voter.user_id) is None
    assert [str(r) for r in ZipCoverage.ranges_for(1)] == [
        "52242-0001 to 0004",
        "52242-0006 to 0010",
    ]


def test_address_change_reassigns_voter(world: World) -> None:
    cover(world, 1, "52242-0001", "0010")
    cover(world, 2, "52242-0050")
    with DBService.transaction():
        address = Address.get_by_user_id(world.voter.user_id)
        assert address is not None
        address.update(zip_plus4="0050")
        assert assign_voter(world.voter.user_id, actor_user_id=world.voter.user_id) == 2
    assert precinct_of(world.voter.user_id) == 2


def test_account_settings_address_change_reassigns_voter(world: World) -> None:
    cover(world, 1, "52242-0001", "0010")
    cover(world, 2, "52242-0050")
    status, _, _ = post(
        "/users/update",
        world.voter,
        "/account_settings",
        address="9 Oak St",
        zip_code="52242",
        zip_plus4="0050",
        password=PASSWORD,
    )
    assert status == HTTPStatus.OK
    assert precinct_of(world.voter.user_id) == 2
    # An uncovered ZIP+4 leaves the Voter unassigned but keeps the address.
    post(
        "/users/update",
        world.voter,
        "/account_settings",
        address="9 Oak St",
        zip_code="52242",
        zip_plus4="9999",
        password=PASSWORD,
    )
    assert precinct_of(world.voter.user_id) is None
    address = Address.get_by_user_id(world.voter.user_id)
    assert address is not None and address.zip_plus4 == "9999"


def test_poll_manager_address_never_changes_their_precinct(world: World) -> None:
    cover(world, 1, "52242-0001", "0010")
    assign_manager(2, world.manager.user_id, actor_user_id=world.admin.user_id)
    with DBService.transaction():
        Address.create(
            user_id=world.manager.user_id,
            street="3 Elm St",
            zip_code="52242",
            zip_plus4="0001",
        )
        assign_voter(world.manager.user_id, actor_user_id=world.manager.user_id)
    assert precinct_of(world.manager.user_id) == 2


# --------------------------------------------------- constituencies, managers


def test_one_constituency_per_elected_body(world: World) -> None:
    admin = world.admin.user_id
    assert PrecinctConstituency.link(
        1, actor_user_id=admin, elected_body="City Council", constituency_id=2
    )
    assert not PrecinctConstituency.link(
        1, actor_user_id=admin, elected_body="City Council", constituency_id=2
    )
    PrecinctConstituency.link(
        1, actor_user_id=admin, elected_body="U.S. House", constituency_id=1
    )
    # Replacing the City Council link keeps one link for that body.
    with pytest.raises(PrecinctError, match="already linked as a U.S. House"):
        PrecinctConstituency.link(
            1, actor_user_id=admin, elected_body="City Council", constituency_id=1
        )
    links = {
        link.elected_body: link.constituency_id
        for link in PrecinctConstituency.for_precinct(1)
    }
    assert links == {"City Council": 2, "U.S. House": 1}
    PrecinctConstituency.unlink(1, "City Council", actor_user_id=admin)
    assert [link.elected_body for link in PrecinctConstituency.for_precinct(1)] == [
        "U.S. House"
    ]


def test_only_poll_managers_can_be_assigned(world: World) -> None:
    for user_id in (world.voter.user_id, world.admin.user_id, 999):
        with pytest.raises(PrecinctError, match="Poll Manager role"):
            assign_manager(1, user_id, actor_user_id=world.admin.user_id)
    assert assign_manager(1, world.manager.user_id, actor_user_id=world.admin.user_id)
    assign_manager(1, world.other_manager.user_id, actor_user_id=world.admin.user_id)
    assert {user_id for user_id, _ in precinct_managers(1)} == {
        world.manager.user_id,
        world.other_manager.user_id,
    }
    # Assigning elsewhere moves the manager; they manage one precinct.
    assign_manager(2, world.manager.user_id, actor_user_id=world.admin.user_id)
    assert precinct_of(world.manager.user_id) == 2
    unassign_manager(2, world.manager.user_id, actor_user_id=world.admin.user_id)
    assert precinct_of(world.manager.user_id) is None
    assert audit_actions().count("precinct_manager_assigned") == 3


# -------------------------------------------------------- election eligibility


def test_eligibility_snapshot_is_fixed_at_election_start(world: World) -> None:
    cover(world, 1, "52242-0001", "0010")
    cover(world, 2, "52242-0050")
    add_election(1, "Underway", UNDERWAY, [1])
    add_election(2, "Future", FUTURE, [1, 2])
    assert snapshot_started() == 1
    assert is_eligible(1, world.voter.user_id)
    assert not is_eligible(1, world.neighbor.user_id)  # precinct 2 not participating
    snapshot = DBService.execute(
        text("SELECT user_id, zip_at_start, precinct_id FROM election_eligibility")
    ).all()
    assert [tuple(row) for row in snapshot] == [(world.voter.user_id, "52242", 1)]
    # UC01-A4: moving after the start updates the precinct for future elections only.
    with DBService.transaction():
        address = Address.get_by_user_id(world.voter.user_id)
        assert address is not None
        address.update(zip_plus4="0050")
        assign_voter(world.voter.user_id, actor_user_id=world.voter.user_id)
    assert precinct_of(world.voter.user_id) == 2
    assert is_eligible(1, world.voter.user_id)
    eligibility = DBService.execute(
        text("SELECT precinct_id FROM election_eligibility WHERE election_id = 1")
    ).scalar_one()
    assert eligibility == 1
    assert snapshot_started() == 0  # taken once
    assert "eligibility_snapshot_taken" in audit_actions()


def test_snapshot_precinct_cannot_be_edited(world: World) -> None:
    with pytest.raises(ValueError, match="precinct_id"):
        ElectionEligibility(election_id=1, user_id=1, zip_at_start="52242").update(
            precinct_id=2
        )


def test_unassigned_and_pending_voters_are_not_eligible(world: World) -> None:
    cover(world, 1, "52242-0001", "0100")
    with DBService.transaction() as db:
        db.exec(
            text(
                "UPDATE account SET account_status = 'Pending' WHERE user_id = :id"
            ).bindparams(id=world.neighbor.user_id)
        )
    add_election(1, "Underway", UNDERWAY, [1])
    snapshot_started()
    assert is_eligible(1, world.voter.user_id)
    assert not is_eligible(1, world.neighbor.user_id)


def test_started_election_freezes_coverage_and_links(world: World) -> None:
    cover(world, 1, "52242-0001")
    add_election(1, "Underway", UNDERWAY, [1])
    add_election(2, "Over", PAST, [2])
    admin = world.admin.user_id
    for change in (
        lambda: cover(world, 1, "52242-0002"),
        lambda: ZipCoverage.remove(
            1, parse_zip_range("52242-0001"), actor_user_id=admin
        ),
        lambda: PrecinctConstituency.link(
            1, actor_user_id=admin, elected_body="City Council", constituency_id=2
        ),
    ):
        with pytest.raises(PrecinctError, match="Underway") as caught:
            change()
        assert caught.value.status == HTTPStatus.CONFLICT
    # Contacts and managers may still change; ended elections freeze nothing.
    assert PrecinctProfile.save(1, actor_user_id=admin, **PROFILE)
    assert assign_manager(1, world.manager.user_id, actor_user_id=admin)
    assert cover(world, 2, "52242-0050") == 1


# -------------------------------------------------------------- authorization


@pytest.mark.parametrize("who", ["manager", "voter"])
def test_non_administrators_are_denied(world: World, who: str) -> None:
    actor = getattr(world, who)
    assert get("/precincts", actor)[0] == HTTPStatus.FORBIDDEN
    assert get("/precincts/manage?precinct_id=1", actor)[0] == HTTPStatus.FORBIDDEN
    status, _, _ = post(
        "/precincts/coverage/add",
        actor,
        "/precincts",
        precinct_id="1",
        zip_start="52242-0001",
    )
    assert status == HTTPStatus.FORBIDDEN
    with pytest.raises(PermissionError):
        cover(world._replace(admin=actor), 1, "52242-0001")
    assert ZipCoverage.count_for(1) == 0


def test_signed_out_requests_are_unauthorized(world: World) -> None:
    assert get("/precincts", None)[0] == HTTPStatus.UNAUTHORIZED


def test_forged_form_is_rejected(world: World) -> None:
    status, _, _ = post(
        "/precincts/coverage/add",
        world.admin,
        "/precincts",
        precinct_id="1",
        zip_start="52242-0001",
        csrf_token="forged",
    )
    assert status == HTTPStatus.FORBIDDEN
    assert ZipCoverage.count_for(1) == 0


def test_manage_page_shows_summary_and_escapes_names(world: World) -> None:
    with DBService.transaction() as db:
        db.exec(
            text(
                "UPDATE precinct SET precinct_name = '<b>North</b>' WHERE precinct_id = 1"
            )
        )
    cover(world, 1, "52242-0001", "0010")
    assign_manager(1, world.manager.user_id, actor_user_id=world.admin.user_id)
    status, body = get("/precincts/manage?precinct_id=1", world.admin)
    assert status == HTTPStatus.OK
    from support.http import page_data

    assert "<b>North</b>" not in body
    detail = page_data(body)["detail"]
    assert detail["precinct"]["precinct_name"] == "<b>North</b>"
    assert detail["voters"] == 1
    assert detail["coverage"] == [
        {"zip_code": "52242", "first": "0001", "last": "0010"}
    ]
    status, body = get("/precincts", world.admin)
    assert status == HTTPStatus.OK
    assert page_data(body)["unassigned"] == 1  # the neighbour is unassigned


def test_full_admin_flow_over_http_redirects_with_notices(world: World) -> None:
    for path, fields, notice in (
        ("/precincts/profile", PROFILE, "profile"),
        (
            "/precincts/coverage/add",
            {"zip_start": "52242-0001", "zip_end": "0010"},
            "coverage_added",
        ),
        (
            "/precincts/constituency/link",
            {"elected_body": "City Council", "constituency_id": "2"},
            "linked",
        ),
        (
            "/precincts/manager/assign",
            {"manager_id": str(world.manager.user_id)},
            "assigned",
        ),
        (
            "/precincts/manager/unassign",
            {"manager_id": str(world.manager.user_id)},
            "unassigned",
        ),
        (
            "/precincts/constituency/unlink",
            {"elected_body": "City Council"},
            "unlinked",
        ),
        (
            "/precincts/coverage/remove",
            {"zip_start": "52242-0001", "zip_end": "0010"},
            "coverage_removed",
        ),
    ):
        status, headers, body = post(
            path, world.admin, "/precincts", precinct_id="1", **fields
        )
        assert status == HTTPStatus.SEE_OTHER, (path, body)
        assert headers["Location"] == f"/precincts/manage?precinct_id=1&notice={notice}"
