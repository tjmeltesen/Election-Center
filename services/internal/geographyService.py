"""Authorized geography form workflows using independent table model APIs.

Collects form/duplicate errors before writes. Models enforce constraints, audit
transactions, and unused-only parent moves; omitted precinct mapping is preserved.
"""

from http import HTTPStatus

from models.auditing.audit import Audit
from models.geographic import (
    GEOGRAPHY_LEVELS,
    GEOGRAPHY_MODELS,
    GEOGRAPHY_PARENTS,
    GEOGRAPHY_ROLES,
    City,
    Constituency,
    County,
    Precinct,
    State,
    delete_geography_unit,
)
from models.geographic.dependencies import DependencyCount, count_dependencies
from models.geographic import GeographyInput
from models.geographic.errors import GeographyValidationError
from services.security.geographyValidation import check_geography_input


def _raise_problems(errors: dict[str, str], duplicate: bool) -> None:
    if errors:
        raise GeographyValidationError(
            errors, HTTPStatus.CONFLICT if duplicate else HTTPStatus.BAD_REQUEST
        )


def list_states() -> list[State]:
    return State.get_all()


def list_counties(state_id: int | None = None) -> list[County]:
    if state_id is None:
        return County.get_all()
    return County.get_by_state(state_id)


def list_cities(county_id: int | None = None) -> list[City]:
    if county_id is None:
        return City.get_all()
    return City.get_by_county(county_id)


def list_precincts(city_id: int | None = None) -> list[Precinct]:
    if city_id is None:
        return Precinct.get_all()
    return Precinct.get_by_city(city_id)


def list_constituencies(city_id: int | None = None) -> list[Constituency]:
    if city_id is None:
        return Constituency.get_all()
    return Constituency.get_by_city(city_id)


def _state_duplicates(
    clean: GeographyInput, unit_id: int | None, problems: dict[str, str]
) -> dict[str, str]:
    duplicates: dict[str, str] = {}
    if "code" not in problems:
        same_code = State.get_by_code(clean.code)
        if same_code is not None and same_code.state_id != unit_id:
            duplicates["code"] = "A state with this code already exists"
    if "name" not in problems:
        same_name = State.get_by_name(clean.name)
        if same_name is not None and same_name.state_id != unit_id:
            duplicates["name"] = "A state with this name already exists"
    return duplicates


def create_state(data: GeographyInput, session_token: str | None) -> State:
    actor_user_id = Audit.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("state", data)
    duplicates = _state_duplicates(clean, None, errors)
    _raise_problems({**errors, **duplicates}, bool(duplicates))
    return State.create(
        state_code=clean.code, state_name=clean.name, actor_user_id=actor_user_id
    )


def get_state(state_id: int) -> State | None:
    return State.get_by_id(state_id)


def update_state(
    state_id: int, data: GeographyInput, session_token: str | None
) -> tuple[State, bool]:
    actor_user_id = Audit.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("state", data)
    existing = State.get_by_id(state_id)
    if existing is None:
        _raise_problems(errors, False)
        raise GeographyValidationError(
            {"save": "This state no longer exists"}, HTTPStatus.NOT_FOUND
        )
    duplicates = _state_duplicates(clean, state_id, errors)
    _raise_problems({**errors, **duplicates}, bool(duplicates))
    state = existing
    changed = state.update(
        actor_user_id=actor_user_id, state_code=clean.code, state_name=clean.name
    )
    return state, changed


def state_choices() -> list[tuple[int, str]]:
    return [
        (state.state_id, f"{state.state_name} ({state.state_code})")
        for state in State.get_all()
    ]


def create_county(data: GeographyInput, session_token: str | None) -> County:
    actor_user_id = Audit.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("county", data)
    duplicate = False
    state = None
    if "parent_id" not in errors:
        state = State.get_by_id(int(clean.parent_id))
        if state is None:
            errors["parent_id"] = "Select an existing state"
        elif (
            "name" not in errors
            and County.get_by_name(state.state_id, clean.name) is not None
        ):
            errors["name"] = "A county with this name already exists in this state"
            duplicate = True
    _raise_problems(errors, duplicate)
    assert state is not None
    return County.create(
        state_id=state.state_id, county_name=clean.name, actor_user_id=actor_user_id
    )


def get_county(county_id: int) -> County | None:
    return County.get_by_id(county_id)


def update_county(
    county_id: int, data: GeographyInput, session_token: str | None
) -> tuple[County, bool]:
    actor_user_id = Audit.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("county", data, creating=False)
    existing = County.get_by_id(county_id)
    if existing is None:
        _raise_problems(errors, False)
        raise GeographyValidationError(
            {"save": "This county no longer exists"}, HTTPStatus.NOT_FOUND
        )
    state_id = _edit_parent("county", existing.state_id, clean, errors)
    duplicate = False
    if "name" not in errors and "parent_id" not in errors:
        other = County.get_by_name(state_id, clean.name)
        if other is not None and other.county_id != county_id:
            errors["name"] = "A county with this name already exists in this state"
            duplicate = True
    _raise_problems(errors, duplicate)
    county = existing
    changes: dict[str, str | int] = {"county_name": clean.name}
    if clean.parent_id:
        changes["state_id"] = state_id
    changed = county.update(actor_user_id=actor_user_id, **changes)
    return county, changed


def county_choices() -> list[tuple[int, str]]:
    codes = {state.state_id: state.state_code for state in State.get_all()}
    return [
        (
            county.county_id,
            (
                f"{county.county_name}, {codes[county.state_id]}"
                if county.state_id in codes
                else county.county_name
            ),
        )
        for county in County.get_all()
    ]


def create_city(data: GeographyInput, session_token: str | None) -> City:
    actor_user_id = Audit.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("city", data)
    duplicate = False
    county = None
    if "parent_id" not in errors:
        county = County.get_by_id(int(clean.parent_id))
        if county is None:
            errors["parent_id"] = "Select an existing county"
        elif (
            "name" not in errors
            and City.get_by_name(county.county_id, clean.name) is not None
        ):
            errors["name"] = "A city with this name already exists in this county"
            duplicate = True
    _raise_problems(errors, duplicate)
    assert county is not None
    return City.create(
        county_id=county.county_id, city_name=clean.name, actor_user_id=actor_user_id
    )


def get_city(city_id: int) -> City | None:
    return City.get_by_id(city_id)


def update_city(
    city_id: int, data: GeographyInput, session_token: str | None
) -> tuple[City, bool]:
    actor_user_id = Audit.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("city", data, creating=False)
    existing = City.get_by_id(city_id)
    if existing is None:
        _raise_problems(errors, False)
        raise GeographyValidationError(
            {"save": "This city no longer exists"}, HTTPStatus.NOT_FOUND
        )
    county_id = _edit_parent("city", existing.county_id, clean, errors)
    duplicate = False
    if "name" not in errors and "parent_id" not in errors:
        other = City.get_by_name(county_id, clean.name)
        if other is not None and other.city_id != city_id:
            errors["name"] = "A city with this name already exists in this county"
            duplicate = True
    _raise_problems(errors, duplicate)
    city = existing
    changes: dict[str, str | int] = {"city_name": clean.name}
    if clean.parent_id:
        changes["county_id"] = county_id
    changed = city.update(actor_user_id=actor_user_id, **changes)
    return city, changed


def city_choices() -> list[tuple[int, str]]:
    codes = {state.state_id: state.state_code for state in State.get_all()}
    counties = {county.county_id: county for county in County.get_all()}
    choices = []
    for city in City.get_all():
        county = counties.get(city.county_id)
        if county is None:
            choices.append((city.city_id, city.city_name))
            continue
        code = codes.get(county.state_id)
        place = f"{county.county_name}, {code}" if code else county.county_name
        choices.append((city.city_id, f"{city.city_name} ({place})"))
    return choices


def create_precinct(data: GeographyInput, session_token: str | None) -> Precinct:
    actor_user_id = Audit.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("precinct", data)
    duplicate = False
    city = None
    if "parent_id" not in errors:
        city = City.get_by_id(int(clean.parent_id))
        if city is None:
            errors["parent_id"] = "Select an existing city"
        elif (
            "name" not in errors
            and Precinct.get_by_name(city.city_id, clean.name) is not None
        ):
            errors["name"] = "A precinct with this name already exists in this city"
            duplicate = True
    _raise_problems(errors, duplicate)
    assert city is not None
    return Precinct.create(
        city_id=city.city_id, precinct_name=clean.name, actor_user_id=actor_user_id
    )


def get_precinct(precinct_id: int) -> Precinct | None:
    return Precinct.get_by_id(precinct_id)


def constituency_choices(precinct_id: int) -> list[tuple[int, str]]:
    precinct = Precinct.get_by_id(precinct_id)
    if precinct is None:
        return []
    return [
        (constituency.constituency_id, constituency.constituency_name)
        for constituency in Constituency.get_by_city(precinct.city_id)
    ]


def update_precinct(
    precinct_id: int, data: GeographyInput, session_token: str | None
) -> tuple[Precinct, bool]:
    actor_user_id = Audit.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("precinct", data, creating=False)
    existing = Precinct.get_by_id(precinct_id)
    if existing is None:
        _raise_problems(errors, False)
        raise GeographyValidationError(
            {"save": "This precinct no longer exists"}, HTTPStatus.NOT_FOUND
        )
    city_id = _edit_parent("precinct", existing.city_id, clean, errors)
    duplicate = False
    if "name" not in errors and "parent_id" not in errors:
        other = Precinct.get_by_name(city_id, clean.name)
        if other is not None and other.precinct_id != precinct_id:
            errors["name"] = "A precinct with this name already exists in this city"
            duplicate = True
    constituency_id = existing.constituency_id
    if clean.constituency_id is not None and "constituency_id" not in errors:
        constituency_id = int(clean.constituency_id) if clean.constituency_id else None
    if (
        constituency_id is not None
        and "constituency_id" not in errors
        and "parent_id" not in errors
        and (clean.constituency_id is not None or city_id != existing.city_id)
    ):
        constituency_id, problem = _same_city_constituency(constituency_id, city_id)
        errors.update(problem)
    _raise_problems(errors, duplicate)
    precinct = existing
    changes: dict[str, str | int | None] = {"precinct_name": clean.name}
    if clean.parent_id:
        changes["city_id"] = city_id
    if clean.constituency_id is not None:
        changes["constituency_id"] = constituency_id
    changed = precinct.update(actor_user_id=actor_user_id, **changes)
    return precinct, changed


def _edit_parent(
    level: str, stored_parent_id: int, clean: GeographyInput, errors: dict[str, str]
) -> int:
    if not clean.parent_id or "parent_id" in errors:
        return stored_parent_id
    parent = GEOGRAPHY_PARENTS[level]
    parent_id = int(clean.parent_id)
    if GEOGRAPHY_MODELS[parent].get_by_id(parent_id) is None:
        errors["parent_id"] = f"Select an existing {parent}"
    return parent_id


def _same_city_constituency(
    constituency_id: int, city_id: int
) -> tuple[int | None, dict[str, str]]:
    constituency = Constituency.get_by_id(constituency_id)
    if constituency is None:
        return None, {
            "constituency_id": (
                "That constituency no longer exists. "
                "Reload the form and pick one from the list."
            )
        }
    if constituency.city_id != city_id:
        there = City.get_by_id(constituency.city_id)
        here = City.get_by_id(city_id)
        return None, {
            "constituency_id": (
                f"{constituency.constituency_name} is in "
                f"{there.city_name if there else 'another city'}, but this "
                f"precinct is in {here.city_name if here else 'a different city'}. "
                "A precinct can only be mapped to a constituency in its own city."
            )
        }
    return constituency.constituency_id, {}


def create_constituency(
    data: GeographyInput, session_token: str | None
) -> Constituency:
    actor_user_id = Audit.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("constituency", data)
    duplicate = False
    city = None
    if "parent_id" not in errors:
        city = City.get_by_id(int(clean.parent_id))
        if city is None:
            errors["parent_id"] = "Select an existing city"
        elif (
            "name" not in errors
            and Constituency.get_by_name(city.city_id, clean.name) is not None
        ):
            errors["name"] = "A constituency with this name already exists in this city"
            duplicate = True
    _raise_problems(errors, duplicate)
    assert city is not None
    return Constituency.create(
        city_id=city.city_id, constituency_name=clean.name, actor_user_id=actor_user_id
    )


def get_constituency(constituency_id: int) -> Constituency | None:
    return Constituency.get_by_id(constituency_id)


def update_constituency(
    constituency_id: int, data: GeographyInput, session_token: str | None
) -> tuple[Constituency, bool]:
    actor_user_id = Audit.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("constituency", data, creating=False)
    existing = Constituency.get_by_id(constituency_id)
    if existing is None:
        _raise_problems(errors, False)
        raise GeographyValidationError(
            {"save": "This electoral constituency no longer exists"},
            HTTPStatus.NOT_FOUND,
        )
    city_id = _edit_parent("constituency", existing.city_id, clean, errors)
    duplicate = False
    if "name" not in errors and "parent_id" not in errors:
        other = Constituency.get_by_name(city_id, clean.name)
        if other is not None and other.constituency_id != constituency_id:
            errors["name"] = "A constituency with this name already exists in this city"
            duplicate = True
    _raise_problems(errors, duplicate)
    constituency = existing
    changes: dict[str, str | int] = {"constituency_name": clean.name}
    if clean.parent_id:
        changes["city_id"] = city_id
    changed = constituency.update(actor_user_id=actor_user_id, **changes)
    return constituency, changed


def parent_choices(level: str) -> list[tuple[int, str]]:
    if level == "county":
        return state_choices()
    if level == "city":
        return county_choices()
    if level in ("precinct", "constituency"):
        return city_choices()
    return []


def _join_counts(counts: list[DependencyCount]) -> str:
    texts = [count.text() for count in counts]
    if len(texts) == 1:
        return texts[0]
    return ", ".join(texts[:-1]) + f" and {texts[-1]}"


def dependency_note(level: str, unit_id: int) -> str:
    noun = GEOGRAPHY_LEVELS[level].lower()
    counts = count_dependencies(level, unit_id)
    if not counts:
        return f"Nothing else depends on this {noun}."
    return f"This {noun} is in use by {_join_counts(counts)}."


def delete_blocker(level: str, unit_id: int) -> str | None:
    counts = count_dependencies(level, unit_id)
    if not counts:
        return None
    noun = GEOGRAPHY_LEVELS[level].lower()
    return (
        f"This {noun} can't be deleted because it is in use by "
        f"{_join_counts(counts)}. Remove or reassign them first."
    )


def delete_unit(level: str, unit_id: int, session_token: str | None) -> str:
    actor_user_id = Audit.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    if level not in GEOGRAPHY_LEVELS:
        raise ValueError("Unsupported geographic level")
    if load_unit(level, unit_id) is None:
        raise GeographyValidationError(
            {"save": f"This {GEOGRAPHY_LEVELS[level].lower()} no longer exists"},
            HTTPStatus.NOT_FOUND,
        )
    blocker = delete_blocker(level, unit_id)
    if blocker is not None:
        raise GeographyValidationError({"save": blocker}, HTTPStatus.CONFLICT)
    return delete_geography_unit(level, unit_id, actor_user_id=actor_user_id)


def mapping_choices(level: str, unit_id: int) -> list[tuple[int, str]]:
    if level == "precinct":
        return constituency_choices(unit_id)
    return []


def create_unit(level: str, data: GeographyInput, session_token: str | None) -> str:
    if level == "state":
        return create_state(data, session_token).state_name
    if level == "county":
        return create_county(data, session_token).county_name
    if level == "city":
        return create_city(data, session_token).city_name
    if level == "precinct":
        return create_precinct(data, session_token).precinct_name
    if level == "constituency":
        return create_constituency(data, session_token).constituency_name
    raise ValueError("Unsupported geographic level")


def update_unit(
    level: str, unit_id: int, data: GeographyInput, session_token: str | None
) -> tuple[str, bool]:
    if level == "state":
        state, changed = update_state(unit_id, data, session_token)
        return state.state_name, changed
    if level == "county":
        county, changed = update_county(unit_id, data, session_token)
        return county.county_name, changed
    if level == "city":
        city, changed = update_city(unit_id, data, session_token)
        return city.city_name, changed
    if level == "precinct":
        precinct, changed = update_precinct(unit_id, data, session_token)
        return precinct.precinct_name, changed
    if level == "constituency":
        constituency, changed = update_constituency(unit_id, data, session_token)
        return constituency.constituency_name, changed
    raise ValueError("Unsupported geographic level")


def load_unit(level: str, unit_id: int) -> GeographyInput | None:
    if level == "state":
        state = get_state(unit_id)
        if state is not None:
            return GeographyInput(name=state.state_name, code=state.state_code)
    elif level == "county":
        county = get_county(unit_id)
        if county is not None:
            return GeographyInput(
                name=county.county_name, parent_id=str(county.state_id)
            )
    elif level == "city":
        city = get_city(unit_id)
        if city is not None:
            return GeographyInput(name=city.city_name, parent_id=str(city.county_id))
    elif level == "precinct":
        precinct = get_precinct(unit_id)
        if precinct is not None:
            return GeographyInput(
                name=precinct.precinct_name,
                parent_id=str(precinct.city_id),
                constituency_id=str(precinct.constituency_id or ""),
            )
    elif level == "constituency":
        constituency = get_constituency(unit_id)
        if constituency is not None:
            return GeographyInput(
                name=constituency.constituency_name,
                parent_id=str(constituency.city_id),
            )
    else:
        raise ValueError("Unsupported geographic level")
    return None
