from __future__ import annotations

from dataclasses import dataclass
from http import HTTPStatus

from mysql.connector.errors import IntegrityError

from models.auditdata import AuditAction, GeographyAuditData
from models.dbservice import DBService
from models.geography_input import GeographyValidationError

# the database's error numbers for a duplicate entry
# for a parent row that doesn't exist
# and for a row that other rows still point at
DUPLICATE_ENTRY = 1062
MISSING_PARENT = 1452
STILL_IN_USE = 1451

# only these two roles can use the geography pages
GEOGRAPHY_ROLES = {"Administrator", "Poll Manager"}

# the levels that can be added, every level has an add form now
GEOGRAPHY_CREATE_LEVELS = ("state", "county", "city", "precinct", "constituency")

# the levels that can be edited, every level has an edit form now
GEOGRAPHY_EDIT_LEVELS = ("state", "county", "city", "precinct", "constituency")

# the levels that can be deleted, every level has a delete page now
GEOGRAPHY_DELETE_LEVELS = ("state", "county", "city", "precinct", "constituency")

# where each level is stored, for deleting
# table, id column, name column
# then the column that goes in the audit summary next to the name, and its label
# a state saves its code, everything else saves the id of its parent
_DELETE_COLUMNS: dict[str, tuple[str, str, str, str, str]] = {
    "state": ("state", "state_id", "state_name", "state_code", "code"),
    "county": ("county", "county_id", "county_name", "state_id", "state_id"),
    "city": ("city", "city_id", "city_name", "county_id", "county_id"),
    "precinct": ("precinct", "precinct_id", "precinct_name", "city_id", "city_id"),
    "constituency": (
        "electoral_constituency",
        "constituency_id",
        "constituency_name",
        "city_id",
        "city_id",
    ),
}


# the five levels, biggest to smallest
# left side = the url value
# right side = the name shown on screen
GEOGRAPHY_LEVELS: dict[str, str] = {
    "state": "State",
    "county": "County",
    "city": "City",
    "precinct": "Precinct",
    "constituency": "Electoral Constituency",
}


# the level each one lives under, states have no parent so they aren't listed
GEOGRAPHY_PARENTS: dict[str, str] = {
    "county": "state",
    "city": "county",
    "precinct": "city",
    "constituency": "city",
}


# the 409 error for a state code or name that another state already has
def _duplicate_state() -> GeographyValidationError:
    return GeographyValidationError(
        {"save": "A state with this code or name already exists"},
        HTTPStatus.CONFLICT,
    )


# one state row
# get_all = every state, A to Z by name
# get_by_id, get_by_code, get_by_name = one state, or None if it isn't there
# create = adds a state and gives it back with its new id
# update = saves this state's code and name, true if something changed
# actor_user_id = the account doing it, saved in the audit log with the state
# a duplicate code or name raises a 409 error instead of a database error
@dataclass
class StateData:
    state_id: int
    state_code: str
    state_name: str

    @staticmethod
    def get_all() -> list[StateData]:
        rows = DBService.get_rows(
            "SELECT state_id, state_code, state_name FROM state ORDER BY state_name"
        )
        return [StateData(**row) for row in rows]

    @staticmethod
    def get_by_id(state_id: int) -> StateData | None:
        row = DBService.get_row(
            "SELECT state_id, state_code, state_name FROM state WHERE state_id = %s",
            (state_id,),
        )
        return StateData(**row) if row is not None else None

    @staticmethod
    def get_by_code(state_code: str) -> StateData | None:
        row = DBService.get_row(
            "SELECT state_id, state_code, state_name FROM state "
            "WHERE state_code = %s",
            (state_code,),
        )
        return StateData(**row) if row is not None else None

    @staticmethod
    def get_by_name(state_name: str) -> StateData | None:
        row = DBService.get_row(
            "SELECT state_id, state_code, state_name FROM state "
            "WHERE state_name = %s",
            (state_name,),
        )
        return StateData(**row) if row is not None else None

    @staticmethod
    def create(state_code: str, state_name: str, *, actor_user_id: int) -> StateData:
        if not state_code or not state_name:
            raise ValueError("A state code and name are required")
        # the state and its audit event are saved in one transaction
        # if either fails, neither is kept
        try:
            with DBService.transaction() as cursor:
                cursor.execute(
                    "INSERT INTO state (state_code, state_name) VALUES (%s, %s)",
                    (state_code, state_name),
                )
                state_id = cursor.lastrowid
                if state_id is None or state_id <= 0:
                    raise RuntimeError("State creation returned no state")
                GeographyAuditData.record(
                    cursor,
                    actor_user_id=actor_user_id,
                    action=AuditAction.GEOGRAPHY_CREATED,
                    table_name="state",
                    row_id=state_id,
                    summary=f"code={state_code}; name={state_name}",
                )
        except IntegrityError as error:
            if error.errno != DUPLICATE_ENTRY:
                raise
            raise _duplicate_state() from None
        saved = StateData.get_by_id(state_id)
        if saved is None:
            raise RuntimeError("State creation returned no state")
        return saved

    # saves this state's code and name over what's in the database
    # gives back true if something changed, false if nothing did
    # the row is locked while it's read so two edits can't cross each other
    # the change and its audit event are saved in one transaction
    # an event is only written when something actually changed
    def update(self, *, actor_user_id: int) -> bool:
        if self.state_id <= 0 or not self.state_code or not self.state_name:
            raise ValueError("An existing state with a code and name is required")
        try:
            with DBService.transaction() as cursor:
                cursor.execute(
                    "SELECT state_code, state_name FROM state "
                    "WHERE state_id = %s FOR UPDATE",
                    (self.state_id,),
                )
                previous = cursor.fetchone()
                # the state was removed while they were editing it
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This state no longer exists"}, HTTPStatus.NOT_FOUND
                    )
                # note each field that's different, old value then new value
                changes = []
                if previous["state_code"] != self.state_code:
                    changes.append(
                        f"code: {previous['state_code']} -> {self.state_code}"
                    )
                if previous["state_name"] != self.state_name:
                    changes.append(
                        f"name: {previous['state_name']} -> {self.state_name}"
                    )
                if not changes:
                    return False
                cursor.execute(
                    "UPDATE state SET state_code = %s, state_name = %s "
                    "WHERE state_id = %s",
                    (self.state_code, self.state_name, self.state_id),
                )
                GeographyAuditData.record(
                    cursor,
                    actor_user_id=actor_user_id,
                    action=AuditAction.GEOGRAPHY_UPDATED,
                    table_name="state",
                    row_id=self.state_id,
                    summary="; ".join(changes),
                )
        except IntegrityError as error:
            if error.errno != DUPLICATE_ENTRY:
                raise
            raise _duplicate_state() from None
        return True


# the 409 error for a county name that's already used in the same state
def _duplicate_county() -> GeographyValidationError:
    return GeographyValidationError(
        {"name": "A county with this name already exists in this state"},
        HTTPStatus.CONFLICT,
    )


# one county row, state_id = the state it lives in
# get_by_state = just the counties in one state, A to Z
# get_by_name = the county with that name inside one state, or None
# create = adds a county under a state and gives it back with its new id
# update = saves this county's name, true if it changed, the state can't be moved
# actor_user_id = the account doing it, saved in the audit log with the county
# a duplicate name in the same state raises a 409 error
# a state that's gone raises a 400 error on the parent field
@dataclass
class CountyData:
    county_id: int
    state_id: int
    county_name: str

    @staticmethod
    def get_all() -> list[CountyData]:
        rows = DBService.get_rows(
            "SELECT county_id, state_id, county_name FROM county "
            "ORDER BY county_name, county_id"
        )
        return [CountyData(**row) for row in rows]

    @staticmethod
    def get_by_state(state_id: int) -> list[CountyData]:
        rows = DBService.get_rows(
            "SELECT county_id, state_id, county_name FROM county "
            "WHERE state_id = %s ORDER BY county_name",
            (state_id,),
        )
        return [CountyData(**row) for row in rows]

    @staticmethod
    def get_by_id(county_id: int) -> CountyData | None:
        row = DBService.get_row(
            "SELECT county_id, state_id, county_name FROM county "
            "WHERE county_id = %s",
            (county_id,),
        )
        return CountyData(**row) if row is not None else None

    @staticmethod
    def get_by_name(state_id: int, county_name: str) -> CountyData | None:
        row = DBService.get_row(
            "SELECT county_id, state_id, county_name FROM county "
            "WHERE state_id = %s AND county_name = %s",
            (state_id, county_name),
        )
        return CountyData(**row) if row is not None else None

    @staticmethod
    def create(state_id: int, county_name: str, *, actor_user_id: int) -> CountyData:
        if state_id <= 0 or not county_name:
            raise ValueError("An existing state and a county name are required")
        # the county and its audit event are saved in one transaction
        # if either fails, neither is kept
        try:
            with DBService.transaction() as cursor:
                cursor.execute(
                    "INSERT INTO county (state_id, county_name) VALUES (%s, %s)",
                    (state_id, county_name),
                )
                county_id = cursor.lastrowid
                if county_id is None or county_id <= 0:
                    raise RuntimeError("County creation returned no county")
                GeographyAuditData.record(
                    cursor,
                    actor_user_id=actor_user_id,
                    action=AuditAction.GEOGRAPHY_CREATED,
                    table_name="county",
                    row_id=county_id,
                    summary=f"state_id={state_id}; name={county_name}",
                )
        except IntegrityError as error:
            # the same name in the same state, or the state vanished just now
            if error.errno == DUPLICATE_ENTRY:
                raise _duplicate_county() from None
            if error.errno == MISSING_PARENT:
                raise GeographyValidationError(
                    {"parent_id": "Select an existing state"}
                ) from None
            raise
        saved = CountyData.get_by_id(county_id)
        if saved is None:
            raise RuntimeError("County creation returned no county")
        return saved

    # saves this county's name over what's in the database
    # gives back true if the name changed, false if nothing did
    # the row is locked while it's read so two edits can't cross each other
    # the change and its audit event are saved in one transaction
    # an event is only written when something actually changed
    def update(self, *, actor_user_id: int) -> bool:
        if self.county_id <= 0 or not self.county_name:
            raise ValueError("An existing county with a name is required")
        try:
            with DBService.transaction() as cursor:
                cursor.execute(
                    "SELECT county_name FROM county WHERE county_id = %s FOR UPDATE",
                    (self.county_id,),
                )
                previous = cursor.fetchone()
                # the county was removed while they were editing it
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This county no longer exists"}, HTTPStatus.NOT_FOUND
                    )
                if previous["county_name"] == self.county_name:
                    return False
                cursor.execute(
                    "UPDATE county SET county_name = %s WHERE county_id = %s",
                    (self.county_name, self.county_id),
                )
                GeographyAuditData.record(
                    cursor,
                    actor_user_id=actor_user_id,
                    action=AuditAction.GEOGRAPHY_UPDATED,
                    table_name="county",
                    row_id=self.county_id,
                    summary=f"name: {previous['county_name']} -> {self.county_name}",
                )
        except IntegrityError as error:
            if error.errno != DUPLICATE_ENTRY:
                raise
            raise _duplicate_county() from None
        return True


# the 409 error for a city name that's already used in the same county
def _duplicate_city() -> GeographyValidationError:
    return GeographyValidationError(
        {"name": "A city with this name already exists in this county"},
        HTTPStatus.CONFLICT,
    )


# one city row, county_id = the county it lives in
# get_by_county = just the cities in one county, A to Z
# get_by_name = the city with that name inside one county, or None
# create = adds a city under a county and gives it back with its new id
# update = saves this city's name, true if it changed, the county can't be moved
# actor_user_id = the account doing it, saved in the audit log with the city
# a duplicate name in the same county raises a 409 error
# a county that's gone raises a 400 error on the parent field
@dataclass
class CityData:
    city_id: int
    county_id: int
    city_name: str

    @staticmethod
    def get_all() -> list[CityData]:
        rows = DBService.get_rows(
            "SELECT city_id, county_id, city_name FROM city "
            "ORDER BY city_name, city_id"
        )
        return [CityData(**row) for row in rows]

    @staticmethod
    def get_by_county(county_id: int) -> list[CityData]:
        rows = DBService.get_rows(
            "SELECT city_id, county_id, city_name FROM city "
            "WHERE county_id = %s ORDER BY city_name",
            (county_id,),
        )
        return [CityData(**row) for row in rows]

    @staticmethod
    def get_by_id(city_id: int) -> CityData | None:
        row = DBService.get_row(
            "SELECT city_id, county_id, city_name FROM city WHERE city_id = %s",
            (city_id,),
        )
        return CityData(**row) if row is not None else None

    @staticmethod
    def get_by_name(county_id: int, city_name: str) -> CityData | None:
        row = DBService.get_row(
            "SELECT city_id, county_id, city_name FROM city "
            "WHERE county_id = %s AND city_name = %s",
            (county_id, city_name),
        )
        return CityData(**row) if row is not None else None

    @staticmethod
    def create(county_id: int, city_name: str, *, actor_user_id: int) -> CityData:
        if county_id <= 0 or not city_name:
            raise ValueError("An existing county and a city name are required")
        # the city and its audit event are saved in one transaction
        # if either fails, neither is kept
        try:
            with DBService.transaction() as cursor:
                cursor.execute(
                    "INSERT INTO city (county_id, city_name) VALUES (%s, %s)",
                    (county_id, city_name),
                )
                city_id = cursor.lastrowid
                if city_id is None or city_id <= 0:
                    raise RuntimeError("City creation returned no city")
                GeographyAuditData.record(
                    cursor,
                    actor_user_id=actor_user_id,
                    action=AuditAction.GEOGRAPHY_CREATED,
                    table_name="city",
                    row_id=city_id,
                    summary=f"county_id={county_id}; name={city_name}",
                )
        except IntegrityError as error:
            # the same name in the same county, or the county vanished just now
            if error.errno == DUPLICATE_ENTRY:
                raise _duplicate_city() from None
            if error.errno == MISSING_PARENT:
                raise GeographyValidationError(
                    {"parent_id": "Select an existing county"}
                ) from None
            raise
        saved = CityData.get_by_id(city_id)
        if saved is None:
            raise RuntimeError("City creation returned no city")
        return saved

    # saves this city's name over what's in the database
    # gives back true if the name changed, false if nothing did
    # the row is locked while it's read so two edits can't cross each other
    # the change and its audit event are saved in one transaction
    # an event is only written when something actually changed
    def update(self, *, actor_user_id: int) -> bool:
        if self.city_id <= 0 or not self.city_name:
            raise ValueError("An existing city with a name is required")
        try:
            with DBService.transaction() as cursor:
                cursor.execute(
                    "SELECT city_name FROM city WHERE city_id = %s FOR UPDATE",
                    (self.city_id,),
                )
                previous = cursor.fetchone()
                # the city was removed while they were editing it
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This city no longer exists"}, HTTPStatus.NOT_FOUND
                    )
                if previous["city_name"] == self.city_name:
                    return False
                cursor.execute(
                    "UPDATE city SET city_name = %s WHERE city_id = %s",
                    (self.city_name, self.city_id),
                )
                GeographyAuditData.record(
                    cursor,
                    actor_user_id=actor_user_id,
                    action=AuditAction.GEOGRAPHY_UPDATED,
                    table_name="city",
                    row_id=self.city_id,
                    summary=f"name: {previous['city_name']} -> {self.city_name}",
                )
        except IntegrityError as error:
            if error.errno != DUPLICATE_ENTRY:
                raise
            raise _duplicate_city() from None
        return True


# the 409 error for a constituency name that's already used in the same city
def _duplicate_constituency() -> GeographyValidationError:
    return GeographyValidationError(
        {"name": "A constituency with this name already exists in this city"},
        HTTPStatus.CONFLICT,
    )


# one electoral constituency row, city_id = the city it lives in
# get_by_city = just the constituencies in one city, A to Z
# get_by_name = the constituency with that name inside one city, or None
# create = adds a constituency under a city and gives it back with its new id
# update = saves this constituency's name, true if it changed
# the city can't be moved and the precincts mapped to it stay mapped
# actor_user_id = the account doing it, saved in the audit log with the constituency
# the audit log calls this table electoral_constituency
# a duplicate name in the same city raises a 409 error
# a city that's gone raises a 400 error on the parent field
@dataclass
class ConstituencyData:
    constituency_id: int
    city_id: int
    constituency_name: str

    @staticmethod
    def get_all() -> list[ConstituencyData]:
        rows = DBService.get_rows(
            "SELECT constituency_id, city_id, constituency_name "
            "FROM electoral_constituency ORDER BY constituency_name, constituency_id"
        )
        return [ConstituencyData(**row) for row in rows]

    @staticmethod
    def get_by_city(city_id: int) -> list[ConstituencyData]:
        rows = DBService.get_rows(
            "SELECT constituency_id, city_id, constituency_name "
            "FROM electoral_constituency WHERE city_id = %s ORDER BY constituency_name",
            (city_id,),
        )
        return [ConstituencyData(**row) for row in rows]

    @staticmethod
    def get_by_id(constituency_id: int) -> ConstituencyData | None:
        row = DBService.get_row(
            "SELECT constituency_id, city_id, constituency_name "
            "FROM electoral_constituency WHERE constituency_id = %s",
            (constituency_id,),
        )
        return ConstituencyData(**row) if row is not None else None

    @staticmethod
    def get_by_name(city_id: int, constituency_name: str) -> ConstituencyData | None:
        row = DBService.get_row(
            "SELECT constituency_id, city_id, constituency_name "
            "FROM electoral_constituency "
            "WHERE city_id = %s AND constituency_name = %s",
            (city_id, constituency_name),
        )
        return ConstituencyData(**row) if row is not None else None

    @staticmethod
    def create(
        city_id: int, constituency_name: str, *, actor_user_id: int
    ) -> ConstituencyData:
        if city_id <= 0 or not constituency_name:
            raise ValueError("An existing city and a constituency name are required")
        # the constituency and its audit event are saved in one transaction
        # if either fails, neither is kept
        try:
            with DBService.transaction() as cursor:
                cursor.execute(
                    "INSERT INTO electoral_constituency (city_id, constituency_name) "
                    "VALUES (%s, %s)",
                    (city_id, constituency_name),
                )
                constituency_id = cursor.lastrowid
                if constituency_id is None or constituency_id <= 0:
                    raise RuntimeError("Constituency creation returned no constituency")
                GeographyAuditData.record(
                    cursor,
                    actor_user_id=actor_user_id,
                    action=AuditAction.GEOGRAPHY_CREATED,
                    table_name="electoral_constituency",
                    row_id=constituency_id,
                    summary=f"city_id={city_id}; name={constituency_name}",
                )
        except IntegrityError as error:
            # the same name in the same city, or the city vanished just now
            if error.errno == DUPLICATE_ENTRY:
                raise _duplicate_constituency() from None
            if error.errno == MISSING_PARENT:
                raise GeographyValidationError(
                    {"parent_id": "Select an existing city"}
                ) from None
            raise
        saved = ConstituencyData.get_by_id(constituency_id)
        if saved is None:
            raise RuntimeError("Constituency creation returned no constituency")
        return saved

    # saves this constituency's name over what's in the database
    # gives back true if the name changed, false if nothing did
    # only the name is written, the city and the mapped precincts stay as they are
    # the row is locked while it's read so two edits can't cross each other
    # the change and its audit event are saved in one transaction
    # an event is only written when something actually changed
    def update(self, *, actor_user_id: int) -> bool:
        if self.constituency_id <= 0 or not self.constituency_name:
            raise ValueError("An existing constituency with a name is required")
        try:
            with DBService.transaction() as cursor:
                cursor.execute(
                    "SELECT constituency_name FROM electoral_constituency "
                    "WHERE constituency_id = %s FOR UPDATE",
                    (self.constituency_id,),
                )
                previous = cursor.fetchone()
                # the constituency was removed while they were editing it
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This electoral constituency no longer exists"},
                        HTTPStatus.NOT_FOUND,
                    )
                if previous["constituency_name"] == self.constituency_name:
                    return False
                cursor.execute(
                    "UPDATE electoral_constituency SET constituency_name = %s "
                    "WHERE constituency_id = %s",
                    (self.constituency_name, self.constituency_id),
                )
                GeographyAuditData.record(
                    cursor,
                    actor_user_id=actor_user_id,
                    action=AuditAction.GEOGRAPHY_UPDATED,
                    table_name="electoral_constituency",
                    row_id=self.constituency_id,
                    summary=(
                        f"name: {previous['constituency_name']} "
                        f"-> {self.constituency_name}"
                    ),
                )
        except IntegrityError as error:
            if error.errno != DUPLICATE_ENTRY:
                raise
            raise _duplicate_constituency() from None
        return True


# the 409 error for a precinct name that's already used in the same city
def _duplicate_precinct() -> GeographyValidationError:
    return GeographyValidationError(
        {"name": "A precinct with this name already exists in this city"},
        HTTPStatus.CONFLICT,
    )


# the 400 error for a constituency that turned out to be gone or in another city
# the service checks this first with a friendlier message, this is the backstop
# for when the constituency changed between that check and the save
def _bad_constituency() -> GeographyValidationError:
    return GeographyValidationError(
        {
            "constituency_id": (
                "That constituency can't be used for this precinct, it was removed "
                "or is in a different city. Reload the form and try again."
            )
        }
    )


# one precinct row, city_id = the city it lives in
# constituency_id = the constituency it's mapped to, None means not mapped yet
# get_by_city = just the precincts in one city, A to Z
# get_by_name = the precinct with that name inside one city, or None
# create = adds an unmapped precinct under a city and gives it back
# update = saves this precinct's name and constituency, true if either changed
# the city can't be moved, the constituency has to be one in the same city
# actor_user_id = the account doing it, saved in the audit log with the precinct
# a duplicate name in the same city raises a 409 error
# a city that's gone raises a 400 error on the parent field
# a constituency from another city raises a 400 error on the constituency field
@dataclass
class PrecinctData:
    precinct_id: int
    city_id: int
    precinct_name: str
    constituency_id: int | None = None

    @staticmethod
    def get_all() -> list[PrecinctData]:
        rows = DBService.get_rows(
            "SELECT precinct_id, city_id, precinct_name, constituency_id "
            "FROM precinct ORDER BY precinct_name, precinct_id"
        )
        return [PrecinctData(**row) for row in rows]

    @staticmethod
    def get_by_city(city_id: int) -> list[PrecinctData]:
        rows = DBService.get_rows(
            "SELECT precinct_id, city_id, precinct_name, constituency_id "
            "FROM precinct WHERE city_id = %s ORDER BY precinct_name",
            (city_id,),
        )
        return [PrecinctData(**row) for row in rows]

    @staticmethod
    def get_by_id(precinct_id: int) -> PrecinctData | None:
        row = DBService.get_row(
            "SELECT precinct_id, city_id, precinct_name, constituency_id "
            "FROM precinct WHERE precinct_id = %s",
            (precinct_id,),
        )
        return PrecinctData(**row) if row is not None else None

    @staticmethod
    def get_by_name(city_id: int, precinct_name: str) -> PrecinctData | None:
        row = DBService.get_row(
            "SELECT precinct_id, city_id, precinct_name, constituency_id "
            "FROM precinct WHERE city_id = %s AND precinct_name = %s",
            (city_id, precinct_name),
        )
        return PrecinctData(**row) if row is not None else None

    @staticmethod
    def create(city_id: int, precinct_name: str, *, actor_user_id: int) -> PrecinctData:
        if city_id <= 0 or not precinct_name:
            raise ValueError("An existing city and a precinct name are required")
        # the precinct and its audit event are saved in one transaction
        # if either fails, neither is kept
        # a new precinct has no constituency yet
        try:
            with DBService.transaction() as cursor:
                cursor.execute(
                    "INSERT INTO precinct (city_id, precinct_name) VALUES (%s, %s)",
                    (city_id, precinct_name),
                )
                precinct_id = cursor.lastrowid
                if precinct_id is None or precinct_id <= 0:
                    raise RuntimeError("Precinct creation returned no precinct")
                GeographyAuditData.record(
                    cursor,
                    actor_user_id=actor_user_id,
                    action=AuditAction.GEOGRAPHY_CREATED,
                    table_name="precinct",
                    row_id=precinct_id,
                    summary=f"city_id={city_id}; name={precinct_name}",
                )
        except IntegrityError as error:
            # the same name in the same city, or the city vanished just now
            if error.errno == DUPLICATE_ENTRY:
                raise _duplicate_precinct() from None
            if error.errno == MISSING_PARENT:
                raise GeographyValidationError(
                    {"parent_id": "Select an existing city"}
                ) from None
            raise
        saved = PrecinctData.get_by_id(precinct_id)
        if saved is None:
            raise RuntimeError("Precinct creation returned no precinct")
        return saved

    # saves this precinct's name and constituency mapping over what's in the database
    # gives back true if either changed, false if nothing did
    # the city is never written, the composite foreign key in the database also makes
    # sure the constituency lives in this precinct's city
    # the row is locked while it's read so two edits can't cross each other
    # the change and its audit event are saved in one transaction
    # an event is only written when something actually changed
    # a constituency from another city or one that's gone raises a 400 error
    def update(self, *, actor_user_id: int) -> bool:
        if self.precinct_id <= 0 or not self.precinct_name:
            raise ValueError("An existing precinct with a name is required")
        try:
            with DBService.transaction() as cursor:
                cursor.execute(
                    "SELECT precinct_name, constituency_id FROM precinct "
                    "WHERE precinct_id = %s FOR UPDATE",
                    (self.precinct_id,),
                )
                previous = cursor.fetchone()
                # the precinct was removed while they were editing it
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This precinct no longer exists"},
                        HTTPStatus.NOT_FOUND,
                    )
                # one piece in the audit summary for each thing that changed
                changes = []
                if previous["precinct_name"] != self.precinct_name:
                    changes.append(
                        f"name: {previous['precinct_name']} -> {self.precinct_name}"
                    )
                if previous["constituency_id"] != self.constituency_id:
                    changes.append(
                        f"constituency_id: {previous['constituency_id'] or 'none'}"
                        f" -> {self.constituency_id or 'none'}"
                    )
                if not changes:
                    return False
                cursor.execute(
                    "UPDATE precinct SET precinct_name = %s, constituency_id = %s "
                    "WHERE precinct_id = %s",
                    (self.precinct_name, self.constituency_id, self.precinct_id),
                )
                GeographyAuditData.record(
                    cursor,
                    actor_user_id=actor_user_id,
                    action=AuditAction.GEOGRAPHY_UPDATED,
                    table_name="precinct",
                    row_id=self.precinct_id,
                    summary="; ".join(changes),
                )
        except IntegrityError as error:
            if error.errno == MISSING_PARENT:
                raise _bad_constituency() from None
            if error.errno != DUPLICATE_ENTRY:
                raise
            raise _duplicate_precinct() from None
        return True


# deletes one unit at any level and gives back the name it had
# the row is locked while it's read, then removed
# the delete and its audit event are saved in one transaction
# if either fails, neither is kept
# a unit that's gone raises a 404 error
# a unit that other rows still point at raises a 409 error, the database refuses it
# the service checks for dependents first, this is the backstop for a change that
# slipped in between that check and this delete
def delete_geography_unit(level: str, unit_id: int, *, actor_user_id: int) -> str:
    if level not in _DELETE_COLUMNS:
        raise ValueError("Unsupported geographic level")
    if unit_id <= 0:
        raise ValueError("An existing unit is required")
    table, id_column, name_column, extra_column, extra_label = _DELETE_COLUMNS[level]
    noun = GEOGRAPHY_LEVELS[level].lower()
    try:
        with DBService.transaction() as cursor:
            cursor.execute(
                f"SELECT {name_column} AS name, {extra_column} AS extra "
                f"FROM {table} WHERE {id_column} = %s FOR UPDATE",
                (unit_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise GeographyValidationError(
                    {"save": f"This {noun} no longer exists"}, HTTPStatus.NOT_FOUND
                )
            cursor.execute(f"DELETE FROM {table} WHERE {id_column} = %s", (unit_id,))
            GeographyAuditData.record(
                cursor,
                actor_user_id=actor_user_id,
                action=AuditAction.GEOGRAPHY_DELETED,
                table_name=table,
                row_id=unit_id,
                summary=f"{extra_label}={row['extra']}; name={row['name']}",
            )
    except IntegrityError as error:
        if error.errno != STILL_IN_USE:
            raise
        raise GeographyValidationError(
            {"save": f"This {noun} is still in use and can't be deleted"},
            HTTPStatus.CONFLICT,
        ) from None
    return str(row["name"])
