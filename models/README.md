# Working with models

## Three pieces for models

| Piece              | Purpose                                         | Example                                | Writes to the database?     |
| ------------------ | ----------------------------------------------- | -------------------------------------- | --------------------------- |
| Input model        | Validate and normalize submitted fields         | `CityBase`, `UserBase`                 | No                          |
| Table model        | Map one table and hold a row's values           | `City(SQLModel, table=True)`           | Construction alone does not |
| Persistence method | Validate inputs and execute database operations | `City.create(...)`, `city.update(...)` | Yes                         |

Each concrete table inherits directly from `SQLModel`. There is no shared CRUD
base and no `create_input` or `update_input` attribute. Methods refer to their
input classes directly. Each user, review, geographic, and writable election table has one input class in its own module.
Create methods enforce required fields. Update methods reject create-only fields. A `Relationship` connects row instances; it does not
make one table inherit another table's methods.

SQLModel distinguishes table mappings from non-table data models in its
[multiple-models tutorial](https://sqlmodel.tiangolo.com/tutorial/fastapi/multiple-models/).
The `.create()` and `.update()` methods in this repository are our application
code, not methods automatically supplied by SQLModel.

## Folder Structure

| Location                             | Contents                                                                                         |
| ------------------------------------ | ------------------------------------------------------------------------------------------------ |
| [users/](users/)                     | Account, User, Address, Role, Session, and Recovery                                              |
| [geographic/](geographic/)           | State, County, City, Precinct, and Constituency                                                  |
| [elections/](elections/)             | Election, participation, eligibility, ballot sources, and ballot records                         |
| [auditing/](auditing/)               | One mapped Audit class plus geography/search recording functions                                 |
| [reviews/](reviews/)                 | ProfileRequest and IdentificationEvidence tables, inputs, and separate read-only display queries |
| [voter_search.py](voter_search.py)   | Joined read queries and search result structures                                                 |
| [dbservice.py](dbservice.py)         | Connections, sessions, execution, and transaction ownership                                      |
| [schema.py](schema.py)               | Imports concrete table classes to register their metadata                                        |
| [../db/schema.sql](../db/schema.sql) | MySQL table definitions and database constraints                                                 |

The geographic package also has [dependencies.py](geographic/dependencies.py) for
assignment/reference counts, unused-only parent-move checks, deletion dispatch, and [errors.py](geographic/errors.py) for
sanitized field errors and database-error translation.

## Everyday usage

### Create and update a geographic row

```python
import models.geographic as geography

# admin_id and county_id identify existing database rows.
city = geography.city.create(
    actor_user_id=admin_id,
    county_id=county_id,
    city_name="Cedar Rapids",
)

changed = city.update(actor_user_id=admin_id, city_name="New Name")
```

`geography.city` is an alias for the `City` class, not a City instance or a
database relationship. The same namespace exposes `state`, `county`, `precinct`,
and `constituency`. Direct imports work too:

```python
from models.geographic.city import City

city = City.get_by_id(city_id)
if city is None:
    raise ValueError("City does not exist")

county_cities = City.get_by_county(county_id)
```

Geographic creates require the table's actual field names: `state_code` and
`state_name`, `state_id` and `county_name`, `county_id` and `city_name`, or
`city_id` and the precinct/constituency name. Updates preserve omitted fields.
Changing a parent requires that no records reference the unit. This check runs
while holding the unit's row lock, and the move and audit commit together.
A precinct has at most one constituency through `precinct.constituency_id`;
a constituency may contain multiple precincts. The constituency must belong to
the precinct's city; the database enforces that composite foreign key. Mapping
changes are blocked while a participating election is underway. Elected-body
links are retired; existing databases are consolidated by `db.initdb` without
changing explicit ballot race applicability.

### Instantiate without saving

```python
from models.geographic.city import City

draft = City(county_id=county_id, city_name="Marion")
# No database operation has happened. draft.city_id has no generated ID yet.
```

Use table constructors for trusted internal data. Validate external data through
the input model or the public create/update method; table construction is not a
replacement for the input-validation path.

### Validate without saving

```python
from models.geographic.city import CityBase

submitted = CityBase.model_validate(
    {"county_id": county_id, "city_name": "  Cedar   Rapids  "}
)
assert submitted.city_name == "Cedar Rapids"
fields = submitted.model_dump()
```

`model_validate()` returns a validated input object. `model_dump()` returns a
dictionary. Neither executes SQL. A valid parent ID's shape does not prove that
the parent exists; that is a database/workflow check.

### Update a loaded user

```python
from models.users.user import User

user = User.get_by_id(account_id)  # This lookup uses user_id, not record_id.
if user is None:
    raise ValueError("User does not exist")

user.update(name="Alex Example", phone=None)
```

The method identifies the row from the instance and rejects a supplied
`user_id`. Here the phone is cleared and the email is preserved. Ordinary
attribute assignment changes memory only; call the appropriate persistence method
to validate and save changes.

### Omission, None, and empty text

Update methods use `model_dump(exclude_unset=True)` so defaults do not overwrite
fields that were never supplied. This follows SQLModel's
[partial-update pattern](https://sqlmodel.tiangolo.com/tutorial/fastapi/update/).

| Input           | Meaning                                                               |
| --------------- | --------------------------------------------------------------------- |
| Field omitted   | Preserve its stored value                                             |
| Explicit `None` | Clear it only if that input permits clearing                          |
| `""`            | Apply that field's validator; it might normalize, clear, or reject it |

For example, UserBase converts an empty phone to None. Address ZIP inputs
require five digits when supplied and reject empty text. Do not substitute
`exclude_none=True`: that would discard intentional clearing operations.

Some update inputs use `field: str = Field(default=None)` so omission is allowed
while an explicitly supplied None is rejected. Their defaults are not validated.
Changing `validate_default` changes that behavior; review omission tests first.

## Model API differences

Most creates accept `**values: object` and return the saved model. The methods
below have additional rules; their docstrings and input fields define the details.

| Model                  | Create/update behavior                                                                                                                                                                                                                                                                                                       |
| ---------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Account                | Own account fields only. Privileged creation and management require a session token. Updates return bool, audit changes, and revoke sessions. Pending creation also opens a review request.                                                                                                                                  |
| User                   | Create requires an existing user_id, email, and password_hash. Update accepts personal fields and returns None. Password changes have dedicated methods.                                                                                                                                                                     |
| Address                | Create requires user_id and street. Update uses the instance's user_id and currently marks a saved address verified.                                                                                                                                                                                                         |
| Role                   | Has create and lookup methods. It has no update method.                                                                                                                                                                                                                                                                      |
| Session                | Create accepts user_id, session_token_hash, and expires_at. Update changes expiration/revocation by session_id. revoke accepts exactly one account ID or token hash and returns a row count.                                                                                                                                 |
| Recovery               | Create accepts user_id, code_hash, session_token_hash, and expires_at; returns the stored record, not a raw token. Code verification uses its dedicated conditional-attempt workflow.                                                                                                                                        |
| Geographic tables      | Create/update/remove require actor_user_id and audit in the same transaction. Updates return bool. remove returns the deleted name.                                                                                                                                                                                          |
| Audit                  | create returns a new event. update also returns a new event; it appends to history and leaves the original unchanged.                                                                                                                                                                                                        |
| Election               | Validates the UTC voting window. Updates merge supplied fields with the locked record. remove rejects retained ballots.                                                                                                                                                                                                      |
| ElectionPrecinct       | Uses an election/precinct composite key. update selects by the original pair. update and remove reject changes to a pair with a retained ballot.                                                                                                                                                                             |
| ElectionEligibility    | Uses an election/account composite key. update corrects zip_at_start without changing that identity.                                                                                                                                                                                                                         |
| ProfileRequest         | Create opens a Pending request and returns its stored model. Update accepts a first decision plus reviewer ID, or notification metadata. Decision writes lock and recheck request/account state and revoke sessions. Caller authorization, document usability, auditing, and notifications remain workflow responsibilities. |
| IdentificationEvidence | Create attaches an already-stored document to a request. Update accepts verification metadata only; request ownership and document content are immutable.                                                                                                                                                                    |

### Precinct ballot source API

The election table methods populate the shared election
configuration for workflows that own races, candidates, precinct participation,
and Poll Manager assignments. UC03 consumes these sources for generation and
manages the retained ballot and its availability records. Call the source API
from authorized Python workflows and fixtures.

| Operation                                                                              | Input                                                                        | Result                                                                        |
| -------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| `Race.create`, `Race.update`                                                           | `election_id` and `name` on create. `race_id` and changed fields on update.  | Stored `Race` with a stable ID and election association                       |
| `Candidate.create`, `Candidate.update`                                                 | `race_id` and `name` on create. `candidate_id` and changed fields on update. | Stored `Candidate` with a stable ID and race association                      |
| `RaceApplicability.create`, `RaceApplicability.remove`                                 | `election_id`, `precinct_id`, and `race_id`                                  | A stored link on creation, or `None` on removal                               |
| `ManagerAssignment.assign`, `ManagerAssignment.reassign`, `ManagerAssignment.unassign` | `election_id`, `precinct_id`, and `manager_account_id`                       | The stored election assignment after assign or reassign, or `None` on removal |
| `Race.list_for_election`, `Candidate.list_for_race`                                    | Positive parent ID                                                           | Records ordered by display order and ascending ID                             |
| `RaceApplicability.list_for_precinct`                                                  | Positive participation IDs                                                   | Links ordered by race display order and ascending race ID                     |
| `ManagerAssignment.list_for_election`                                                  | Positive election ID                                                         | Election assignments ordered by manager account ID                            |

Use `Precinct.create` and `ElectionPrecinct.create` to populate geography and
participation first. Source methods accept keyword fields and validate positive IDs, trimmed names, and nonnegative display order. Update
inputs preserve omitted values. Applicability requires an existing participating
precinct and a race in the same election.

Every source mutation requires the keyword argument `actor_user_id` from a
server-resolved signed-in session. Supply it separately from the validated
source data. The mutation rechecks the actor's current Administrator role,
Approved status, and completed password setup. Authorization failure raises
`PermissionError`. Validation, missing records, and conflicts raise
`ValueError` (including Pydantic validation errors). The calling workflow scopes
its use of the internal read operations.

A current Poll Manager can have one assignment per election. Several managers
may share a precinct. Assigning the same pair again returns the existing
assignment. Moving a manager requires `ManagerAssignment.reassign`, and removal must
identify the current precinct as well as the election and manager. The ballot
service checks current role and assignment again whenever a manager uses a ballot.
When no election-specific assignment exists, ballot access uses the manager's
current precinct assignment from Geography. An explicit election assignment takes
precedence; otherwise moving or removing the Geography assignment immediately
changes ballot access, limited to elections in which that precinct participates.

Writes use `DBService.transaction()` and the same election row lock as ballot
generation and approval. Validation and authorization failures roll back the
operation. Change source content and applicability before the election starts.
Once it starts, the API rejects source changes that affect retained ballots in
the corresponding precincts. Election title, window, scheduling zone, and
displayed precinct name follow the same freeze. Before start, edits to those
values can make stored snapshots outdated. An election with a retained ballot
must keep its start in the future when its window changes. Retained ballots
protect their election and participation from removal and their participation
from being moved. Manager assignment changes affect operational access and can
continue after the election starts.

### Election setup workflow

`services/internal/electionService.py` composes the table methods above for the
election setup pages (`/elections`). Each write resolves an Administrator from the
session cookie and runs in one `DBService.transaction()`: `Election.create` with
`created_by`, `ElectionPrecinct` links, `Race`/`Candidate` rows, and
`RaceApplicability` links for the precincts where a race is voted on, followed by
`record_election` from [election_audit.py](auditing/election_audit.py). Election
status (`Scheduled`, `Open`, `Closed`, `Declared`) lives on `Election`;
only `Scheduled` elections accept setup changes. `Race.name` is the race
title and `Candidate.name` is the candidate's full name; `office_name`,
`constituency_id`, `term_length_years`, `unopposed`, and the candidate profile
text fields are nullable additions that ballot generation ignores. Election
titles, race titles within an election, and candidate names within a race are
unique, and form input classes and `ElectionValidationError` are in
[errors.py](elections/errors.py). Deleting an election, race, or candidate uses
`Election.remove`, `Race.remove`, or `Candidate.remove` with a
`*_deleted` audit event in the same transaction; deleting an election also removes
its races, candidates, and precinct links, and an opened election or one with a
retained ballot cannot be deleted.

For reviews, load the table model to make a decision after authorizing the reviewer:

```python
from models.reviews import ProfileRequest, get_review

request = ProfileRequest.get_by_id(request_id)
if request is None:
    raise ValueError("Profile request does not exist")

request.update(
    request_status="Denied",
    reviewer_user_id=authorized_reviewer_id,
    decision_notes="The submitted evidence needs correction.",
)
details = get_review(request_id)  # Read-only joined ReviewDetails, not a table.
```

The complete decision workflow must still write its audit and schedule notification.
Before approving, it must validate the required documents. `get_review` lives in
[review_queries.py](reviews/review_queries.py); pending queue reads remain in
[pending_requests.py](reviews/pending_requests.py).

Datetime inputs declared as `NaiveDatetime` expect UTC values with no timezone
attached. Convert aware values to UTC before removing timezone information:

```python
from datetime import datetime, timedelta, timezone
from models.users.session import Session
from services.security.hashing import generate_token

raw_token, token_hash = generate_token()
expires_at = datetime.now(timezone.utc) + timedelta(minutes=30)
session = Session.create(
    user_id=account_id,
    session_token_hash=token_hash,
    expires_at=expires_at.replace(tzinfo=None),
)
```

The raw token belongs in the authentication workflow; storage receives its hash.
User password hashes and session/recovery hashes are excluded from model dumps.
Creation methods explicitly copy those attributes into the table object before
saving. Preserve that step when changing serialization.

## How DBService works

`DBService.engine()` reads DB_USER, DB_PASSWORD, DB_HOST, DB_PORT, and DB_SCHEMA
from the environment/project `.env`; it creates a MySQL engine with UTC sessions.
Model code uses this shared engine rather than creating its own connection.

`DBService.execute(...)` opens or joins the current session. A standalone call
commits on success and rolls back on failure. An outer transaction owns the commit
when several calls share it. Nested failures mark the transaction for rollback.

```python
from models.dbservice import DBService
from models.users.account import Account
from models.users.address import Address
from models.users.user import User

# Values such as voter_role_id and password come from the trusted workflow.
with DBService.transaction():
    account = Account.create(role_id=voter_role_id)
    user = User.create(
        user_id=account.user_id,
        email="alex@example.com",
        password_hash=User.hash_for_storage(password),
        name="Alex Example",
    )
    Address.create(user_id=account.user_id, street="123 Main St", zip_code="01234")
```

This creates the account, personal record, address, and model-generated side
effects together. Account.create does not create User or Address automatically.
A transaction is not authorization: callers must still apply the workflow's
permission, password, document, and notification rules.

Single-statement writes usually only need execute. Use a transaction when a
read/write sequence, dependent records, or an audit event must succeed together.
An existing row may also need `with_for_update()` while checking its current
state. Notifications should use after-commit callbacks so rollbacks do not send
success messages.

For a custom table query:

```python
from sqlmodel import col, select
from models.dbservice import DBService
from models.users.user import User

user = DBService.execute(
    select(User).where(col(User.email) == "alex@example.com")
).first()
```

SQLModel table selects return scalar model results here; use first/all/one as
appropriate. SQLAlchemy statements selecting columns or joined tuples may return
rows instead. An update/delete statement returns a result with rowcount.

DBService detaches returned records, including inside outer transactions.
`sqlmodel_update()` changes an object in memory; it does not issue an UPDATE by
itself. Application callers should use model methods rather than bypass their
validation, authorization, or auditing through a low-level execute call.

## Add a new model

The following is a proposed `Note` example, not an existing project table.

### 1. Define the database shape

Add the DDL to [schema.sql](../db/schema.sql) and plan the corresponding database
change for an existing installation:

```sql
CREATE TABLE note (
    note_id INT AUTO_INCREMENT PRIMARY KEY,
    title VARCHAR(255) NOT NULL,
    body TEXT NULL
) ENGINE=InnoDB;
```

Keep SQL types, nullability, defaults, indexes, and foreign-key actions aligned
with the mapping. Editing a Python class or the SQL source does not migrate an
existing database. The application does not run create_all at startup; use the
project's database setup/change process. SQLModel explains table registration in
[its metadata tutorial](https://sqlmodel.tiangolo.com/tutorial/create-db-and-table/).

### 2. Define input base

```python
from sqlmodel import Field, SQLModel

class NoteBase(SQLModel):
    model_config = {"extra": "forbid", "hide_input_in_errors": True,
                    "str_strip_whitespace": True}
    title: str = Field(min_length=1, max_length=255)
    body: str | None = None
```

Neither input has table=True. Omit generated primary keys; include required
foreign keys on create. Keep immutable ownership fields out of update inputs.
Use field validators and existing security helpers for normalization or domain
rules. Use a model validator for rules involving several fields, and recheck the
complete merged record when validating a partial update.

### 2. Implement the independent table and methods

For a new `models/example/note.py`:

```python
from typing import ClassVar, Self
from pydantic import ValidationError
from sqlalchemy import Text, update as sql_update
from sqlmodel import Field, SQLModel, col
from models.dbservice import DBService

class NoteBase(SQLModel):
    model_config = {"extra": "forbid", "hide_input_in_errors": True,
                    "str_strip_whitespace": True}
    title: str = Field(min_length=1, max_length=255)
    body: str | None = None

class Note(SQLModel, table=True):
    __tablename__: ClassVar[str] = "note"
    note_id: int | None = Field(default=None, primary_key=True)
    title: str = Field(max_length=255, nullable=False)
    body: str | None = Field(default=None, sa_type=Text)

    @classmethod
    def create(cls, **values: object) -> Self:
        try:
            submitted = NoteBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(error.errors(
                include_input=False, include_context=False
            )) from None
        record = cls(**submitted.model_dump())
        DBService.execute(record)
        return record

    def update(self, **values: object) -> None:
        if self.note_id is None or self.note_id <= 0:
            raise ValueError("An existing note is required")
        try:
            submitted = NoteBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(error.errors(
                include_input=False, include_context=False
            )) from None
        changes = submitted.model_dump(exclude_unset=True)
        if not changes:
            return
        result = DBService.execute(
            sql_update(type(self))
            .where(col(type(self).note_id) == self.note_id)
            .values(**changes)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount == 0:
            raise ValueError("Note does not exist")
        self.sqlmodel_update(changes)
```

Use the domain's sanitized field-error helper when available; the example uses
Pydantic's sanitized error list. Database uniqueness/foreign-key failures are
separate from Pydantic validation. Translate only recognized constraint errors;
let unexpected database failures propagate and roll back.

Add authorization/audit handling when the feature requires it. For rules that
depend on stored values, follow Election.update or the geographic methods rather
than copying the simple single-statement update above.

### 4. Register, expose, and verify

Import the new table in [schema.py](schema.py), for example
`from models.example.note import Note`. Input models do not need table registration.
Expose public classes through the domain's `__init__.py` where useful. Geographic
lowercase aliases are ordinary imports/assignments, not automatic SQLModel APIs.

Check valid and invalid inputs, omitted versus explicitly cleared fields, missing
rows, generated IDs, constraints, and rollback when a dependent write/audit fails.
Keep generated-ID and default behavior consistent with the actual database.

## Add relationships

A foreign-key field stores the connection; Relationship provides object access.
The following standalone example illustrates a new pair of tables, not changes
already present in this repository:

```python
from sqlmodel import Field, Relationship, SQLModel

class Project(SQLModel, table=True):
    project_id: int | None = Field(default=None, primary_key=True)
    name: str
    tasks: list["Task"] = Relationship(back_populates="project")

class Task(SQLModel, table=True):
    task_id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.project_id")
    name: str
    project: Project = Relationship(back_populates="tasks")
```

Here Project.tasks names Task.project through back_populates, and Task.project
names Project.tasks. Relationship attributes do not add list/object columns.
See SQLModel's [relationship attributes](https://sqlmodel.tiangolo.com/tutorial/relationship-attributes/define-relationships-attributes/)
and [back_populates](https://sqlmodel.tiangolo.com/tutorial/relationship-attributes/back-populates/) guides.

Use scalar relationship types for one related row and list types for collections.
A one-to-one relationship also needs a database uniqueness constraint on its
foreign key. Match cascade/delete behavior to the SQL schema; use explicit
ForeignKeyConstraint declarations for composite foreign keys such as the
precinct/constituency same-city constraint.

For many-to-many data, use a mapped link table such as ElectionPrecinct. Links
with extra data may deserve their own methods and inputs. SQLModel documents
[link models here](https://sqlmodel.tiangolo.com/tutorial/many-to-many/create-models-with-link/).

For models in separate files, string forward references and TYPE_CHECKING imports
can avoid circular imports. TYPE_CHECKING imports alone do not register a model
at runtime: import both concrete tables through schema.py before mapper use.

### Load related data before detaching

DBService detaches query results, so a later access to an unloaded relationship
can fail. An outer transaction does not keep execute results attached. Load the
needed relationships as part of the query; for the illustrative Project model:

```python
from sqlalchemy.orm import selectinload
from sqlmodel import select
from models.dbservice import DBService

project = DBService.execute(
    select(Project).options(selectinload(Project.tasks))
).first()
```

Account.get_by_id already joins and eagerly loads its user, role, and precinct.
Prefer these intentional lookup methods over assuming every related attribute
is available after a generic query. Changing a detached relationship collection
also does not save it; persist the appropriate foreign-key/link changes through
the model's allowed operations.

## Troubleshooting during the model migration

Run scripts from the repository root with the project's virtual environment.
An ImportError happens before database operations; check the first missing or
misspelled import in the traceback rather than changing database credentials.

Security services now use the concrete model APIs. Provisioning form validation
accepts a field dictionary and returns normalized fields or raises ValueError
with field messages. Internal services use concrete table APIs and keyword
create/update fields. Account provisioning, role/status changes, credential
resend, and management queries are grouped in `services/internal/accountService.py`.
Its `create_account(fields, session_token)` accepts that dictionary and returns
an `AccountCreationResult` separating the saved ID from the email outcome.
Related account/user/address writes share a transaction; credential replacement
uses `Account.replace_credentials` to invalidate sessions and recovery tokens.
Controllers use the concrete models and domain query modules. Registration
creates Account, User, Address, review, and evidence records in one transaction;
account settings supplies only submitted personal/address fields to update.
Recovery generates the raw token in the controller and passes its hash plus a
naive UTC expiry to Recovery.create. Raw tokens are sent only in cookies.
Controller imports and isolated request flows are checked with SQLite and
mocked delivery/storage; this does not replace live MySQL integration checks.
