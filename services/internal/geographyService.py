from http import HTTPStatus

from models.auditdata import AuditData
from models.geography import (
    GEOGRAPHY_DELETE_LEVELS,
    GEOGRAPHY_LEVELS,
    GEOGRAPHY_ROLES,
    CityData,
    ConstituencyData,
    CountyData,
    PrecinctData,
    StateData,
    delete_geography_unit,
)
from models.geography_dependencies import DependencyCount, count_dependencies
from models.geography_input import GeographyInput, GeographyValidationError
from services.security.geographyValidation import check_geography_input


# raises everything that's wrong with a save, all at once, so the form can show it all
# errors = field name -> message, nothing is raised when it's empty
# duplicate = true if any of it was a duplicate, that makes it a 409
# anything else is a 400
def _raise_problems(errors: dict[str, str], duplicate: bool) -> None:
    if errors:
        raise GeographyValidationError(
            errors, HTTPStatus.CONFLICT if duplicate else HTTPStatus.BAD_REQUEST
        )


# gets every state for the State tab
def list_states() -> list[StateData]:
    return StateData.get_all()


# gets the counties for the County tab
# no state picked = every county, a state picked = just that state's counties
def list_counties(state_id: int | None = None) -> list[CountyData]:
    if state_id is None:
        return CountyData.get_all()
    return CountyData.get_by_state(state_id)


# gets the cities for the City tab
# no county picked = every city, a county picked = just that county's cities
def list_cities(county_id: int | None = None) -> list[CityData]:
    if county_id is None:
        return CityData.get_all()
    return CityData.get_by_county(county_id)


# gets the precincts for the Precinct tab
# no city picked = every precinct, a city picked = just that city's precincts
def list_precincts(city_id: int | None = None) -> list[PrecinctData]:
    if city_id is None:
        return PrecinctData.get_all()
    return PrecinctData.get_by_city(city_id)


# gets the constituencies for the Constituency tab
# no city picked = every constituency, a city picked = just that city's constituencies
def list_constituencies(city_id: int | None = None) -> list[ConstituencyData]:
    if city_id is None:
        return ConstituencyData.get_all()
    return ConstituencyData.get_by_city(city_id)


# collects the messages for any other state that already has this code or name
# both can clash at once, so they're collected and reported together
# unit_id = the state being edited, so it never clashes with itself
# for a new state it's None, so any match is a clash
# problems = fields that already failed their format check, those aren't looked up
def _state_duplicates(
    clean: GeographyInput, unit_id: int | None, problems: dict[str, str]
) -> dict[str, str]:
    duplicates: dict[str, str] = {}
    if "code" not in problems:
        same_code = StateData.get_by_code(clean.code)
        if same_code is not None and same_code.state_id != unit_id:
            duplicates["code"] = "A state with this code already exists"
    if "name" not in problems:
        same_name = StateData.get_by_name(clean.name)
        if same_name is not None and same_name.state_id != unit_id:
            duplicates["name"] = "A state with this name already exists"
    return duplicates


# adds a new state and gives it back
# 1. check they're a logged in Administrator or Poll Manager, even for direct calls
# 2. check and clean what they typed
# 3. look for another state with the same code or name
# 4. if anything is wrong, say all of it at once, a duplicate makes it a 409
# 5. save it, the audit log entry is saved in the same transaction
def create_state(data: GeographyInput, session_token: str | None) -> StateData:
    actor_user_id = AuditData.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("state", data)
    duplicates = _state_duplicates(clean, None, errors)
    _raise_problems({**errors, **duplicates}, bool(duplicates))
    return StateData.create(clean.code, clean.name, actor_user_id=actor_user_id)


# gets one state for the edit form, None if it isn't there
def get_state(state_id: int) -> StateData | None:
    return StateData.get_by_id(state_id)


# changes an existing state and gives back it and whether anything changed
# 1. check they're a logged in Administrator or Poll Manager, even for direct calls
# 2. check and clean what they typed
# 3. make sure the state is still there, if not it's a 404
# 4. look for a different state with the same code or name
# 5. if anything is wrong, say all of it at once, a duplicate makes it a 409
# 6. save it, the audit log entry is saved in the same transaction
# nothing is saved or logged when nothing changed
def update_state(
    state_id: int, data: GeographyInput, session_token: str | None
) -> tuple[StateData, bool]:
    actor_user_id = AuditData.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("state", data)
    if StateData.get_by_id(state_id) is None:
        _raise_problems(errors, False)
        raise GeographyValidationError(
            {"save": "This state no longer exists"}, HTTPStatus.NOT_FOUND
        )
    duplicates = _state_duplicates(clean, state_id, errors)
    _raise_problems({**errors, **duplicates}, bool(duplicates))
    state = StateData(state_id, clean.code, clean.name)
    changed = state.update(actor_user_id=actor_user_id)
    return state, changed


# gets the states a county can be added under, as (id, label) for the dropdown
# the label is the name with the code, like "Iowa (IA)"
def state_choices() -> list[tuple[int, str]]:
    return [
        (state.state_id, f"{state.state_name} ({state.state_code})")
        for state in StateData.get_all()
    ]


# adds a new county under a state and gives it back
# 1. check they're a logged in Administrator or Poll Manager, even for direct calls
# 2. check and clean what they typed, the state has to be picked
# 3. look up the picked state, and the county name in it, if their fields are fine
# 4. if anything is wrong, say all of it at once, a duplicate makes it a 409
# 5. save it, the audit log entry is saved in the same transaction
def create_county(data: GeographyInput, session_token: str | None) -> CountyData:
    actor_user_id = AuditData.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("county", data)
    duplicate = False
    state = None
    if "parent_id" not in errors:
        state = StateData.get_by_id(int(clean.parent_id))
        if state is None:
            errors["parent_id"] = "Select an existing state"
        elif (
            "name" not in errors
            and CountyData.get_by_name(state.state_id, clean.name) is not None
        ):
            errors["name"] = "A county with this name already exists in this state"
            duplicate = True
    _raise_problems(errors, duplicate)
    assert state is not None
    return CountyData.create(state.state_id, clean.name, actor_user_id=actor_user_id)


# gets one county for the edit form, None if it isn't there
def get_county(county_id: int) -> CountyData | None:
    return CountyData.get_by_id(county_id)


# changes an existing county's name and gives back it and whether anything changed
# the state is never changed, an edit that names a different state is refused
# 1. check they're a logged in Administrator or Poll Manager, even for direct calls
# 2. check and clean what they typed
# 3. make sure the county is still there, if not it's a 404
# 4. look for a different state in the edit and another county with the name
# 5. if anything is wrong, say all of it at once, a duplicate makes it a 409
# 6. save it, the audit log entry is saved in the same transaction
# nothing is saved or logged when nothing changed
def update_county(
    county_id: int, data: GeographyInput, session_token: str | None
) -> tuple[CountyData, bool]:
    actor_user_id = AuditData.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("county", data, creating=False)
    existing = CountyData.get_by_id(county_id)
    if existing is None:
        _raise_problems(errors, False)
        raise GeographyValidationError(
            {"save": "This county no longer exists"}, HTTPStatus.NOT_FOUND
        )
    errors.update(_move_problem("county", "state", existing.state_id, data.parent_id))
    duplicate = False
    if "name" not in errors:
        other = CountyData.get_by_name(existing.state_id, clean.name)
        if other is not None and other.county_id != county_id:
            errors["name"] = "A county with this name already exists in this state"
            duplicate = True
    _raise_problems(errors, duplicate)
    county = CountyData(county_id, existing.state_id, clean.name)
    changed = county.update(actor_user_id=actor_user_id)
    return county, changed


# gets the counties a city can be added under, as (id, label) for the dropdown
# the label is the county with its state code, like "Johnson, IA"
def county_choices() -> list[tuple[int, str]]:
    codes = {state.state_id: state.state_code for state in StateData.get_all()}
    return [
        (
            county.county_id,
            (
                f"{county.county_name}, {codes[county.state_id]}"
                if county.state_id in codes
                else county.county_name
            ),
        )
        for county in CountyData.get_all()
    ]


# adds a new city under a county and gives it back
# 1. check they're a logged in Administrator or Poll Manager, even for direct calls
# 2. check and clean what they typed, the county has to be picked
# 3. look up the picked county, and the city name in it, if their fields are fine
# 4. if anything is wrong, say all of it at once, a duplicate makes it a 409
# 5. save it, the audit log entry is saved in the same transaction
def create_city(data: GeographyInput, session_token: str | None) -> CityData:
    actor_user_id = AuditData.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("city", data)
    duplicate = False
    county = None
    if "parent_id" not in errors:
        county = CountyData.get_by_id(int(clean.parent_id))
        if county is None:
            errors["parent_id"] = "Select an existing county"
        elif (
            "name" not in errors
            and CityData.get_by_name(county.county_id, clean.name) is not None
        ):
            errors["name"] = "A city with this name already exists in this county"
            duplicate = True
    _raise_problems(errors, duplicate)
    assert county is not None
    return CityData.create(county.county_id, clean.name, actor_user_id=actor_user_id)


# gets one city for the edit form, None if it isn't there
def get_city(city_id: int) -> CityData | None:
    return CityData.get_by_id(city_id)


# changes an existing city's name and gives back it and whether anything changed
# the county is never changed, an edit that names a different county is refused
# 1. check they're a logged in Administrator or Poll Manager, even for direct calls
# 2. check and clean what they typed
# 3. make sure the city is still there, if not it's a 404
# 4. look for a different county in the edit and another city with the name
# 5. if anything is wrong, say all of it at once, a duplicate makes it a 409
# 6. save it, the audit log entry is saved in the same transaction
# nothing is saved or logged when nothing changed
def update_city(
    city_id: int, data: GeographyInput, session_token: str | None
) -> tuple[CityData, bool]:
    actor_user_id = AuditData.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("city", data, creating=False)
    existing = CityData.get_by_id(city_id)
    if existing is None:
        _raise_problems(errors, False)
        raise GeographyValidationError(
            {"save": "This city no longer exists"}, HTTPStatus.NOT_FOUND
        )
    errors.update(_move_problem("city", "county", existing.county_id, data.parent_id))
    duplicate = False
    if "name" not in errors:
        other = CityData.get_by_name(existing.county_id, clean.name)
        if other is not None and other.city_id != city_id:
            errors["name"] = "A city with this name already exists in this county"
            duplicate = True
    _raise_problems(errors, duplicate)
    city = CityData(city_id, existing.county_id, clean.name)
    changed = city.update(actor_user_id=actor_user_id)
    return city, changed


# gets the cities a precinct can be added under, as (id, label) for the dropdown
# the label is the city with its county and state code, like "Iowa City (Johnson, IA)"
def city_choices() -> list[tuple[int, str]]:
    codes = {state.state_id: state.state_code for state in StateData.get_all()}
    counties = {county.county_id: county for county in CountyData.get_all()}
    choices = []
    for city in CityData.get_all():
        county = counties.get(city.county_id)
        if county is None:
            choices.append((city.city_id, city.city_name))
            continue
        code = codes.get(county.state_id)
        place = f"{county.county_name}, {code}" if code else county.county_name
        choices.append((city.city_id, f"{city.city_name} ({place})"))
    return choices


# adds a new precinct under a city and gives it back
# a new precinct isn't mapped to a constituency, that comes later
# 1. check they're a logged in Administrator or Poll Manager, even for direct calls
# 2. check and clean what they typed, the city has to be picked
# 3. look up the picked city, and the precinct name in it, if their fields are fine
# 4. if anything is wrong, say all of it at once, a duplicate makes it a 409
# 5. save it, the audit log entry is saved in the same transaction
def create_precinct(data: GeographyInput, session_token: str | None) -> PrecinctData:
    actor_user_id = AuditData.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("precinct", data)
    duplicate = False
    city = None
    if "parent_id" not in errors:
        city = CityData.get_by_id(int(clean.parent_id))
        if city is None:
            errors["parent_id"] = "Select an existing city"
        elif (
            "name" not in errors
            and PrecinctData.get_by_name(city.city_id, clean.name) is not None
        ):
            errors["name"] = "A precinct with this name already exists in this city"
            duplicate = True
    _raise_problems(errors, duplicate)
    assert city is not None
    return PrecinctData.create(city.city_id, clean.name, actor_user_id=actor_user_id)


# gets one precinct for the edit form, None if it isn't there
def get_precinct(precinct_id: int) -> PrecinctData | None:
    return PrecinctData.get_by_id(precinct_id)


# the constituencies a precinct can be mapped to, as (id, name) for the dropdown
# only the ones in the precinct's own city, A to Z
def constituency_choices(precinct_id: int) -> list[tuple[int, str]]:
    precinct = PrecinctData.get_by_id(precinct_id)
    if precinct is None:
        return []
    return [
        (constituency.constituency_id, constituency.constituency_name)
        for constituency in ConstituencyData.get_by_city(precinct.city_id)
    ]


# changes an existing precinct's name and constituency mapping
# gives back it and whether anything changed
# the city is never changed
# a form that didn't send the constituency leaves the mapping as it was
# a blank constituency takes the precinct out of its constituency
# 1. check they're a logged in Administrator or Poll Manager, even for direct calls
# 2. check and clean what they typed
# 3. make sure the precinct is still there, if not it's a 404
# 4. look for a different city in the edit, another precinct with the name, and a
#    constituency that's gone or in another city, each only if its field is fine
# 5. if anything is wrong, say all of it at once, a duplicate makes it a 409
# 6. save it, the audit log entry is saved in the same transaction
# nothing is saved or logged when nothing changed
def update_precinct(
    precinct_id: int, data: GeographyInput, session_token: str | None
) -> tuple[PrecinctData, bool]:
    actor_user_id = AuditData.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("precinct", data, creating=False)
    existing = PrecinctData.get_by_id(precinct_id)
    if existing is None:
        _raise_problems(errors, False)
        raise GeographyValidationError(
            {"save": "This precinct no longer exists"}, HTTPStatus.NOT_FOUND
        )
    errors.update(_move_problem("precinct", "city", existing.city_id, data.parent_id))
    duplicate = False
    if "name" not in errors:
        other = PrecinctData.get_by_name(existing.city_id, clean.name)
        if other is not None and other.precinct_id != precinct_id:
            errors["name"] = "A precinct with this name already exists in this city"
            duplicate = True
    constituency_id = existing.constituency_id
    if clean.constituency_id is not None and "constituency_id" not in errors:
        constituency_id = None
        if clean.constituency_id:
            constituency_id, problem = _same_city_constituency(
                int(clean.constituency_id), existing
            )
            errors.update(problem)
    _raise_problems(errors, duplicate)
    precinct = PrecinctData(precinct_id, existing.city_id, clean.name, constituency_id)
    changed = precinct.update(actor_user_id=actor_user_id)
    return precinct, changed


# the problem for an edit that tries to put a unit under a different parent
# a unit lives under exactly one parent, a county in a state, a city in a county,
# a precinct or constituency in a city
# moving one would put everything under it, like a county's cities, in a new place
# so an edit can't do it, they add a new unit under the other parent instead
# a form that didn't send a parent, or sent the same one, has no problem
def _move_problem(
    noun: str, parent_noun: str, stored_parent_id: int, sent_parent_id: str
) -> dict[str, str]:
    sent = sent_parent_id.strip()
    if not sent or sent == str(stored_parent_id):
        return {}
    return {
        "parent_id": (
            f"A {noun} can't be moved to a different {parent_noun}. "
            f"Add a new {noun} in that {parent_noun} instead."
        )
    }


# finds the constituency a precinct is being mapped to and makes sure it fits
# it has to still exist and be in the same city as the precinct
# the message names both cities so it's clear what to fix
# gives back the constituency's id, or None and the problem if it doesn't fit
def _same_city_constituency(
    constituency_id: int, precinct: PrecinctData
) -> tuple[int | None, dict[str, str]]:
    constituency = ConstituencyData.get_by_id(constituency_id)
    if constituency is None:
        return None, {
            "constituency_id": (
                "That constituency no longer exists. "
                "Reload the form and pick one from the list."
            )
        }
    if constituency.city_id != precinct.city_id:
        there = CityData.get_by_id(constituency.city_id)
        here = CityData.get_by_id(precinct.city_id)
        return None, {
            "constituency_id": (
                f"{constituency.constituency_name} is in "
                f"{there.city_name if there else 'another city'}, but this "
                f"precinct is in {here.city_name if here else 'a different city'}. "
                "A precinct can only be mapped to a constituency in its own city."
            )
        }
    return constituency.constituency_id, {}


# adds a new electoral constituency under a city and gives it back
# 1. check they're a logged in Administrator or Poll Manager, even for direct calls
# 2. check and clean what they typed, the city has to be picked
# 3. look up the picked city, and the constituency name in it, if their fields are fine
# 4. if anything is wrong, say all of it at once, a duplicate makes it a 409
# 5. save it, the audit log entry is saved in the same transaction
def create_constituency(
    data: GeographyInput, session_token: str | None
) -> ConstituencyData:
    actor_user_id = AuditData.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("constituency", data)
    duplicate = False
    city = None
    if "parent_id" not in errors:
        city = CityData.get_by_id(int(clean.parent_id))
        if city is None:
            errors["parent_id"] = "Select an existing city"
        elif (
            "name" not in errors
            and ConstituencyData.get_by_name(city.city_id, clean.name) is not None
        ):
            errors["name"] = "A constituency with this name already exists in this city"
            duplicate = True
    _raise_problems(errors, duplicate)
    assert city is not None
    return ConstituencyData.create(
        city.city_id, clean.name, actor_user_id=actor_user_id
    )


# gets one constituency for the edit form, None if it isn't there
def get_constituency(constituency_id: int) -> ConstituencyData | None:
    return ConstituencyData.get_by_id(constituency_id)


# changes an existing constituency's name
# gives back it and whether anything changed
# the city is never changed and the precincts mapped to it stay mapped
# 1. check they're a logged in Administrator or Poll Manager, even for direct calls
# 2. check and clean what they typed
# 3. make sure the constituency is still there, if not it's a 404
# 4. look for a different city in the edit and another constituency with the name
# 5. if anything is wrong, say all of it at once, a duplicate makes it a 409
# 6. save it, the audit log entry is saved in the same transaction
# nothing is saved or logged when nothing changed
def update_constituency(
    constituency_id: int, data: GeographyInput, session_token: str | None
) -> tuple[ConstituencyData, bool]:
    actor_user_id = AuditData.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    clean, errors = check_geography_input("constituency", data, creating=False)
    existing = ConstituencyData.get_by_id(constituency_id)
    if existing is None:
        _raise_problems(errors, False)
        raise GeographyValidationError(
            {"save": "This electoral constituency no longer exists"},
            HTTPStatus.NOT_FOUND,
        )
    errors.update(
        _move_problem("constituency", "city", existing.city_id, data.parent_id)
    )
    duplicate = False
    if "name" not in errors:
        other = ConstituencyData.get_by_name(existing.city_id, clean.name)
        if other is not None and other.constituency_id != constituency_id:
            errors["name"] = "A constituency with this name already exists in this city"
            duplicate = True
    _raise_problems(errors, duplicate)
    constituency = ConstituencyData(constituency_id, existing.city_id, clean.name)
    changed = constituency.update(actor_user_id=actor_user_id)
    return constituency, changed


# the dropdown choices for the parent of a level, empty for levels with no parent
# counties live under a state, cities under a county
# precincts and constituencies both live under a city
def parent_choices(level: str) -> list[tuple[int, str]]:
    if level == "county":
        return state_choices()
    if level == "city":
        return county_choices()
    if level in ("precinct", "constituency"):
        return city_choices()
    return []


# what depends on a unit, like the counties under a state or the voters in a precinct
# only the kinds that have at least one are listed
def unit_dependencies(level: str, unit_id: int) -> list[DependencyCount]:
    return count_dependencies(level, unit_id)


# the counts as one phrase, like "2 cities" or "2 precincts and 1 voter"
def _join_counts(counts: list[DependencyCount]) -> str:
    texts = [count.text() for count in counts]
    if len(texts) == 1:
        return texts[0]
    return ", ".join(texts[:-1]) + f" and {texts[-1]}"


# one line that says what depends on a unit, for the edit form
# no dependents means nothing else points at it
def dependency_note(level: str, unit_id: int) -> str:
    noun = GEOGRAPHY_LEVELS[level].lower()
    counts = count_dependencies(level, unit_id)
    if not counts:
        return f"Nothing else depends on this {noun}."
    return f"This {noun} is in use by {_join_counts(counts)}."


# the warning shown when a unit can't be deleted, None when nothing depends on it
def delete_blocker(level: str, unit_id: int) -> str | None:
    counts = count_dependencies(level, unit_id)
    if not counts:
        return None
    noun = GEOGRAPHY_LEVELS[level].lower()
    return (
        f"This {noun} can't be deleted because it is in use by "
        f"{_join_counts(counts)}. Remove or reassign them first."
    )


# deletes a unit at any level and gives back the name it had
# 1. check they're a logged in Administrator or Poll Manager, even for direct calls
# 2. make sure the unit is still there, if not it's a 404
# 3. refuse it if anything depends on it, with a warning that says what, a 409
# 4. delete it, the audit log entry is saved in the same transaction
# the database refuses the delete too, if a dependent shows up after step 3
def delete_unit(level: str, unit_id: int, session_token: str | None) -> str:
    actor_user_id = AuditData.resolve_actor(
        session_token, allowed_roles=tuple(sorted(GEOGRAPHY_ROLES))
    )
    if level not in GEOGRAPHY_DELETE_LEVELS:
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


# the dropdown choices for what a unit gets mapped to, empty for levels with no mapping
# only precincts are mapped, to a constituency in their own city
def mapping_choices(level: str, unit_id: int) -> list[tuple[int, str]]:
    if level == "precinct":
        return constituency_choices(unit_id)
    return []


# adds a unit at any level that can be added and gives back its saved name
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


# edits a unit at any level that can be edited
# gives back its saved name and whether anything changed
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


# loads one unit as form input so the edit form can show it
# parent_id is the unit it lives under, blank for states
# None means the unit isn't there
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
