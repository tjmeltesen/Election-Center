"""S3 UC01: manage precincts and voter eligibility, against MySQL."""

from http import HTTPStatus
from unittest import mock

import pytest
from sqlalchemy import text

from controllers.register import register
from models.dbservice import DBService
from models.elections.election_eligibility import ElectionEligibility
from models.geographic import GeographyValidationError, Precinct
from models.precincts import (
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
from models.users.account import Account
from models.users.address import Address
from models.users.user import User
from services.external import GmailService
from services.internal.documentStorage import StoredDocument
from support.http import page_data, simulate_request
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
    assert "office_phone" in page_data(body)["errors"]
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


@pytest.mark.parametrize(
    ("role", "zip_code", "zip_plus4", "expected_precinct"),
    [
        ("Voter", "52242", "0007", 1),
        ("Voter", "52242", "0051", 2),
        ("Voter", "52243", "0007", None),
        ("Voter", "52242", "0099", None),
        ("Voter", "52242", "", None),
        ("Poll Manager", "52242", "0007", None),
    ],
)
def test_staff_creation_assigns_the_precinct_for_the_full_zip(
    world: World,
    role: str,
    zip_code: str,
    zip_plus4: str,
    expected_precinct: int | None,
) -> None:
    cover(world, 1, "52242-0001", "0010")
    cover(world, 2, "52242-0048", "0052")
    email = "created@example.test"
    with mock.patch.object(GmailService, "send_email"):
        status, _, _ = post(
            "/users/create",
            world.admin,
            "/users/create",
            role_name=role,
            name="Created Account",
            email=email,
            phone="3195550129",
            carrier="VERIZON",
            dob="1990-05-01",
            address="9 Oak St",
            zip_code=zip_code,
            zip_plus4=zip_plus4,
        )
    assert status == HTTPStatus.CREATED
    user = User.get_by_email(email)
    assert user is not None
    address = Address.get_by_user_id(user.user_id)
    assert address is not None and address.zip_plus4 == (zip_plus4 or None)
    assert precinct_of(user.user_id) == expected_precinct
    assignment = DBService.execute(
        text(
            "SELECT actor_user_id FROM audit_event "
            "WHERE action = 'voter_precinct_assigned' AND affected_user_id = :user_id"
        ).bindparams(user_id=user.user_id)
    ).scalar_one_or_none()
    assert assignment == (
        world.admin.user_id if expected_precinct is not None else None
    )


def test_public_signup_assigns_a_pending_voter_from_zip_coverage(world: World) -> None:
    cover(world, 1, "52242-0001", "0010")
    email = "applicant@example.test"
    with mock.patch(
        "controllers.register.stage_documents",
        return_value=[
            StoredDocument("a" * 64, "image/png"),
            StoredDocument("b" * 64, "image/jpeg"),
        ],
    ):
        response = register(
            password=PASSWORD,
            confirm_password=PASSWORD,
            name="New Voter",
            email=email,
            phone="3195550129",
            carrier="Other",
            address="9 Oak St",
            zip_code="52242",
            zip_plus4="0010",
        )
    assert response.status == HTTPStatus.SEE_OTHER
    user = User.get_by_email(email)
    assert user is not None
    account = Account.get_by_id(user.user_id)
    assert account is not None and account.account_status == "Pending"
    assert account.precinct_id == 1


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
    status, headers, _ = post(
        "/users/update",
        world.voter,
        "/account_settings",
        section="address",
        address="9 Oak St",
        zip_code="52242",
        zip_plus4="0050",
        password=PASSWORD,
    )
    assert status == HTTPStatus.SEE_OTHER
    assert headers["Location"] == "/account_settings"
    assert precinct_of(world.voter.user_id) == 2
    # An uncovered ZIP+4 leaves the Voter unassigned but keeps the address.
    post(
        "/users/update",
        world.voter,
        "/account_settings",
        section="address",
        address="9 Oak St",
        zip_code="52242",
        zip_plus4="9999",
        password=PASSWORD,
    )
    assert precinct_of(world.voter.user_id) is None
    address = Address.get_by_user_id(world.voter.user_id)
    assert address is not None and address.zip_plus4 == "9999"


def test_profile_move_keeps_the_started_elections_original_zip(world: World) -> None:
    cover(world, 1, "52242-0001", "0010")
    cover(world, 2, "52243-0050")
    add_election(1, "Underway", UNDERWAY, [1, 2])

    status, body = get("/account_settings", world.voter)
    assert status == HTTPStatus.OK
    assert page_data(body)["account"]["address"] == "1 Elm St"
    assert "Change address" in body
    assert '<form action="/users/update"' not in body
    status, body = get("/account_settings?edit=address", world.voter)
    assert status == HTTPStatus.OK
    editor = page_data(body)
    assert editor["current_address"] == {
        "address": "1 Elm St",
        "zip_code": "52242",
        "zip_plus4": "0005",
    }
    assert editor["account"] == {"address": "", "zip_code": "", "zip_plus4": ""}

    status, _, rejected = post(
        "/users/update",
        world.voter,
        "/account_settings",
        section="address",
        password="wrong password",
        address="9 Oak St",
        zip_code="52243",
        zip_plus4="0050",
    )
    assert status == HTTPStatus.UNAUTHORIZED
    assert "wrong password" not in rejected
    rejected_data = page_data(rejected)
    assert rejected_data["current_address"] == editor["current_address"]
    assert rejected_data["account"]["address"] == "9 Oak St"

    status, _, _ = post(
        "/users/update",
        world.voter,
        "/account_settings",
        section="address",
        password=PASSWORD,
        address="9 Oak St",
        zip_code="52243",
        zip_plus4="0050",
    )
    assert status == HTTPStatus.SEE_OTHER
    assert precinct_of(world.voter.user_id) == 2
    record = DBService.execute(
        text(
            "SELECT zip_at_start, precinct_id FROM election_eligibility "
            "WHERE election_id = 1 AND user_id = :user_id"
        ).bindparams(user_id=world.voter.user_id)
    ).one()
    assert tuple(record) == ("52242", 1)
    assert (
        page_data(get("/account_settings", world.voter)[1])["account"]["address"]
        == "9 Oak St"
    )


def test_profile_account_update_accepts_contact_fields_only(world: World) -> None:
    status, body = get("/account_settings?edit=account", world.voter)
    assert status == HTTPStatus.OK
    editor = page_data(body)
    assert set(editor["account"]) == {"email", "phone", "carrier"}
    assert editor["current_account"]["email"] == "voter@example.test"
    assert editor["current_account"]["name"] == "Voter voter"
    status, headers, _ = post(
        "/users/update",
        world.voter,
        "/account_settings",
        section="account",
        password=PASSWORD,
        email="updated@example.test",
        phone="3195550131",
        carrier="Other",
    )
    assert status == HTTPStatus.SEE_OTHER
    assert headers["Location"] == "/account_settings"
    profile = page_data(get("/account_settings", world.voter)[1])["account"]
    assert profile["email"] == "updated@example.test"
    assert profile["phone"] == "3195550131"
    status, _, rejected = post(
        "/users/update",
        world.voter,
        "/account_settings",
        section="account",
        password="wrong password",
        email="attempted@example.test",
    )
    assert status == HTTPStatus.UNAUTHORIZED
    rejected_data = page_data(rejected)
    assert rejected_data["current_account"]["email"] == "updated@example.test"
    assert rejected_data["account"]["email"] == "attempted@example.test"

    for field, value in (
        ("name", "Changed name"),
        ("dob", "2000-01-01"),
        ("address", "9 Oak St"),
    ):
        status, _, _ = post(
            "/users/update",
            world.voter,
            "/account_settings",
            section="account",
            password=PASSWORD,
            **{field: value},
        )
        assert status == HTTPStatus.BAD_REQUEST
    assert page_data(get("/account_settings", world.voter)[1])["account"] == profile


def test_profile_password_change_requires_matching_confirmation(world: World) -> None:
    status, page = get("/account_settings?edit=password", world.voter)
    assert status == HTTPStatus.OK
    assert page_data(page)["account"] == {}
    new_password = "different-demo-password"
    status, _, body = post(
        "/users/update",
        world.voter,
        "/account_settings",
        section="password",
        password=PASSWORD,
        new_password=new_password,
        confirm_password="wrong confirmation",
    )
    assert status == HTTPStatus.BAD_REQUEST
    assert new_password not in body
    assert "new_password" in page_data(body)["errors"]
    status, headers, _ = post(
        "/users/update",
        world.voter,
        "/account_settings",
        section="password",
        password=PASSWORD,
        new_password=new_password,
        confirm_password=new_password,
    )
    assert status == HTTPStatus.SEE_OTHER
    assert headers["Location"] == "/login_form.html"
    assert get("/account_settings", world.voter)[0] == HTTPStatus.UNAUTHORIZED
    user = User.get_by_id(world.voter.user_id)
    assert user is not None and user.password_matches(new_password)
    assert not user.password_matches(PASSWORD)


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


def test_one_constituency_per_precinct_is_shared_by_lists_and_management(
    world: World,
) -> None:
    for precinct_id, name in ((1, "North"), (2, "South")):
        status, _, body = post(
            "/geography/edit",
            world.admin,
            "/geography/edit",
            level="precinct",
            unit_id=str(precinct_id),
            name=name,
            parent_id="1",
            constituency_id="1",
        )
        assert status == HTTPStatus.OK, body
    status, body = get("/geography?level=constituency", world.admin)
    assert status == HTTPStatus.OK
    assert page_data(body)["assignment_counts"]["precincts"] == {"1": 2}
    for target, label, expected in (
        ("2", "Ward 3", {"1": 1, "2": 1}),
        ("", None, {"2": 1}),
    ):
        status, _, body = post(
            "/geography/edit",
            world.admin,
            "/geography/edit",
            level="precinct",
            unit_id="1",
            name="North",
            parent_id="1",
            constituency_id=target,
        )
        assert status == HTTPStatus.OK, body
        status, body = get("/precincts/manage?precinct_id=1", world.admin)
        assert status == HTTPStatus.OK
        assert page_data(body)["detail"]["constituency_name"] == label
        status, body = get("/geography?level=precinct", world.admin)
        assert status == HTTPStatus.OK
        assert page_data(body)["assignment_counts"]["constituencies"] == expected


@pytest.mark.parametrize("action", ["link", "unlink"])
def test_retired_elected_body_endpoints_cannot_modify_assignments(
    world: World, action: str
) -> None:
    status, _, _ = post(
        f"/precincts/constituency/{action}",
        world.admin,
        "/precincts",
        precinct_id="1",
        elected_body="Council",
        constituency_id="2",
    )
    assert status == HTTPStatus.NOT_FOUND
    precinct = Precinct.get_by_id(1)
    assert precinct is not None and precinct.constituency_id is None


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


def test_started_election_freezes_coverage(world: World) -> None:
    cover(world, 1, "52242-0001")
    add_election(1, "Underway", UNDERWAY, [1])
    add_election(2, "Over", PAST, [2])
    admin = world.admin.user_id
    for change in (
        lambda: cover(world, 1, "52242-0002"),
        lambda: ZipCoverage.remove(
            1, parse_zip_range("52242-0001"), actor_user_id=admin
        ),
    ):
        with pytest.raises(PrecinctError, match="Underway") as caught:
            change()
        assert caught.value.status == HTTPStatus.CONFLICT
    # Contacts and managers may still change; ended elections freeze nothing.
    assert PrecinctProfile.save(1, actor_user_id=admin, **PROFILE)
    assert assign_manager(1, world.manager.user_id, actor_user_id=admin)
    assert cover(world, 2, "52242-0050") == 1


def test_started_election_freezes_the_single_constituency_mapping(world: World) -> None:
    add_election(1, "Underway", UNDERWAY, [1])
    precinct = Precinct.get_by_id(1)
    assert precinct is not None
    with pytest.raises(GeographyValidationError) as caught:
        precinct.update(actor_user_id=world.admin.user_id, constituency_id=2)
    assert caught.value.status == HTTPStatus.CONFLICT
    assert "cannot change" in caught.value.errors["constituency_id"]
    assert not precinct.update(actor_user_id=world.admin.user_id, constituency_id=None)
    status, _, body = post(
        "/geography/edit",
        world.admin,
        "/geography/edit",
        level="precinct",
        unit_id="1",
        name="Changed",
        parent_id="1",
        constituency_id="2",
    )
    assert status == HTTPStatus.CONFLICT, body
    stored = Precinct.get_by_id(1)
    assert stored is not None
    assert stored.constituency_id is None and stored.precinct_name == "North"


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
    PrecinctProfile.save(1, actor_user_id=world.admin.user_id, **PROFILE)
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
    status, body = get("/geography?level=precinct", world.admin)
    assert status == HTTPStatus.OK
    assert page_data(body)["unassigned"] == 1  # the neighbour is unassigned
    data = page_data(body)
    north = next(
        row for row in data["precinct_rows"] if row["precinct"]["precinct_id"] == 1
    )
    assert north["profile"]["polling_location"] == PROFILE["polling_location"]
    assert north["covered_codes"] == 10
    assert north["managers"] == 1 and north["voters"] == 1
    assert north["manager_names"] == ["Poll Manager manager"]
    assert data["assignment_counts"]["voters"] == {"1": 1}


def test_geography_lists_all_poll_manager_names_and_tracks_moves(world: World) -> None:
    with DBService.transaction() as db:
        manager = db.get(User, world.manager.user_id)
        other = db.get(User, world.other_manager.user_id)
        assert manager is not None and other is not None
        manager.name = "A <b>Manager</b>"
        other.name = "Z Manager"
        db.add(manager)
        db.add(other)
    for actor in (world.manager, world.other_manager):
        assign_manager(1, actor.user_id, actor_user_id=world.admin.user_id)
    status, body = get("/geography?level=precinct", world.admin)
    assert status == HTTPStatus.OK
    assert "A <b>Manager</b>" not in body
    rows = {
        row["precinct"]["precinct_id"]: row for row in page_data(body)["precinct_rows"]
    }
    assert rows[1]["manager_names"] == ["A <b>Manager</b>", "Z Manager"]
    assert rows[1]["managers"] == 2
    assert rows[2]["manager_names"] == []
    assign_manager(2, world.manager.user_id, actor_user_id=world.admin.user_id)
    status, body = get("/geography?level=precinct", world.admin)
    assert status == HTTPStatus.OK
    rows = {
        row["precinct"]["precinct_id"]: row for row in page_data(body)["precinct_rows"]
    }
    assert rows[1]["manager_names"] == ["Z Manager"]
    assert rows[2]["manager_names"] == ["A <b>Manager</b>"]


def test_precinct_bookmark_redirects_to_geography_and_preserves_notices(
    world: World,
) -> None:
    status, header_pairs, _ = simulate_request(
        "GET", "/precincts?notice=profile", cookie=world.admin.cookie
    )
    headers = dict(header_pairs)
    assert status == HTTPStatus.FOUND
    assert headers["Location"] == "/geography?level=precinct&notice=profile"
    status, body = get(headers["Location"], world.admin)
    assert status == HTTPStatus.OK
    from support.http import page_data

    data = page_data(body)
    assert data["level"] == "precinct"
    assert data["message"] == "Polling location and office contact saved."


def test_geography_precinct_filter_keeps_summary_rows_and_prefills_setup(
    world: World,
) -> None:
    with DBService.transaction() as db:
        db.exec(text("INSERT INTO city VALUES (2, 1, 'Coralville')"))
        db.exec(text("INSERT INTO precinct VALUES (3, 2, NULL, 'West')"))
    from support.http import page_data

    status, body = get("/geography?level=precinct&city_id=2", world.admin)
    assert status == HTTPStatus.OK
    data = page_data(body)
    assert [row["precinct_id"] for row in data["precincts"]] == [3]
    assert [row["precinct"]["precinct_id"] for row in data["precinct_rows"]] == [3]
    assert data["precinct_rows"][0]["profile"] is None
    assert data["unassigned"] == 2 and data["edit_csrf_token"]
    status, body = get("/precincts/new?city_id=2", world.admin)
    assert status == HTTPStatus.OK
    assert page_data(body)["values"]["city_id"] == "2"
    assert get("/precincts/new?city_id=999", world.admin)[0] == HTTPStatus.BAD_REQUEST


def test_full_admin_flow_over_http_redirects_with_notices(world: World) -> None:
    for path, fields, notice in (
        ("/precincts/profile", PROFILE, "profile"),
        (
            "/precincts/coverage/add",
            {"zip_start": "52242-0001", "zip_end": "0010"},
            "coverage_added",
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
