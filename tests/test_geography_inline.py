import json
from unittest.mock import patch

import pytest

from controllers.geography import geography_dashboard
from models.geographic import GeographyInput, State
from models.geographic.errors import GeographyValidationError
from services.internal import geographyService
from services.security.hashing import validate_csrf_token


def test_state_list_supplies_assignment_counts_and_edit_scoped_token() -> None:
    states = [
        State(state_id=1, state_name="Iowa", state_code="IA"),
        State(state_id=2, state_name="Illinois", state_code="IL"),
    ]
    with (
        patch(
            "controllers.geography.session.get_session",
            return_value={"role_name": "Administrator"},
        ),
        patch.object(geographyService, "list_states", return_value=states),
        patch(
            "controllers.geography.count_assignments", return_value={"counties": {1: 1}}
        ),
    ):
        response = geography_dashboard(level="state", session_token="test-admin")
    assert response.status == 200
    data = json.loads(response.body)["data"]
    assert data["assignment_counts"] == {"counties": {"1": 1}}
    assert validate_csrf_token("test-admin", "/geography/edit", data["edit_csrf_token"])
    assert not validate_csrf_token(
        "test-admin", "/geography/new", data["edit_csrf_token"]
    )


def test_assignment_lookup_failure_is_not_reported_as_zero_assignments() -> None:
    with (
        patch(
            "controllers.geography.session.get_session",
            return_value={"role_name": "Administrator"},
        ),
        patch.object(geographyService, "list_states", return_value=[]),
        patch(
            "controllers.geography.count_assignments",
            side_effect=RuntimeError("unavailable"),
        ),
    ):
        response = geography_dashboard(session_token="test-admin")
    assert response.status == 503
    data = json.loads(response.body)["data"]
    assert data["message"] == "Unable to load state records."
    assert data["states"] == []


def test_precinct_overview_failure_does_not_show_empty_successful_summaries() -> None:
    with (
        patch(
            "controllers.geography.session.get_session",
            return_value={"role_name": "Administrator"},
        ),
        patch(
            "controllers.geography.precinctService.list_precincts",
            side_effect=RuntimeError("unavailable"),
        ),
    ):
        response = geography_dashboard(level="precinct", session_token="test-admin")
    assert response.status == 503
    data = json.loads(response.body)["data"]
    assert data["message"] == "Unable to load precinct records."
    assert data["precincts"] == data["precinct_rows"] == []
    assert data["unassigned"] is None


@pytest.mark.parametrize(
    ("name", "code", "duplicate", "status", "fields"),
    [
        (" ", "9", None, 400, {"name", "code"}),
        ("Illinois", "IL", State(state_id=2), 409, {"name", "code"}),
    ],
)
def test_inline_state_values_still_use_all_existing_validation(
    name, code, duplicate, status, fields
) -> None:
    existing = State(state_id=1, state_name="Iowa", state_code="IA")
    with (
        patch.object(geographyService.Audit, "resolve_actor", return_value=7),
        patch.object(State, "get_by_id", return_value=existing),
        patch.object(State, "get_by_name", return_value=duplicate),
        patch.object(State, "get_by_code", return_value=duplicate),
        patch.object(State, "update") as update,
        pytest.raises(GeographyValidationError) as caught,
    ):
        geographyService.update_state(
            1, GeographyInput(name=name, code=code), "test-admin"
        )
    assert caught.value.status == status
    assert set(caught.value.errors) == fields
    update.assert_not_called()


def test_state_save_normalizes_both_fields_before_the_audited_update() -> None:
    existing = State(state_id=1, state_name="Iowa", state_code="IA")
    with (
        patch.object(geographyService.Audit, "resolve_actor", return_value=7),
        patch.object(State, "get_by_id", return_value=existing),
        patch.object(State, "get_by_name", return_value=None),
        patch.object(State, "get_by_code", return_value=None),
        patch.object(State, "update", return_value=True) as update,
    ):
        state, changed = geographyService.update_state(
            1, GeographyInput(name="  New   Name  ", code="ab"), "test-admin"
        )
    assert state is existing and changed
    update.assert_called_once_with(
        actor_user_id=7, state_name="New Name", state_code="AB"
    )
