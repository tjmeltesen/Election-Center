"""Populate a freshly initialized database with a fictional, demo-ready world.

Every use case has something to show the moment you sign in:

* Accounts: an Administrator, three Poll Managers (one still has to set a
  password), approved Voters with ID documents, pending registrations to
  review, a denied applicant and a suspended account.
* Geography: Iowa and Illinois, with counties, cities, wards, precincts,
  polling-place profiles and the ZIP+4 coverage from the project scope.
* Elections in every stage: published results, closed and awaiting
  declarations, open for voting (in both states), upcoming with ballots in
  each setup state, and one with no races yet.

Accounts, documents, ZIP coverage, manager assignments, approvals, votes in
open elections and precinct declarations go through the application's own
models and services, so they are validated and audited like real use.
Elections that ended in the past, and their votes, are written directly
because the application cannot create them after the fact.

"""

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from io import BytesIO
import os
from pathlib import Path
import sys

from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlmodel import col, select

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from db.initdb import read_config
from models import schema as tables
from models.dbservice import DBService

DOMAIN = "example.com"
DEMO_PASSWORD = "password"
ADMIN_EMAIL = f"admin@{DOMAIN}"
MYSQL_UNKNOWN_DATABASE = 1049


@dataclass(frozen=True)
class PrecinctSpec:
    key: str
    name: str
    state: str
    county: str
    city: str
    ward: str
    location: str
    coverage: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Person:
    login: str
    name: str
    precinct: str
    zip_plus4: str
    street: str
    dob: date


@dataclass(frozen=True)
class RaceSpec:
    name: str
    office: str
    precincts: tuple[str, ...]
    candidates: tuple[str, ...]
    ward: str | None = None
    term: int = 4


@dataclass(frozen=True)
class ElectionSpec:
    key: str
    name: str
    start_day: int  # days from now; negative is in the past
    end_day: int
    precincts: tuple[str, ...]
    races: tuple[RaceSpec, ...]
    ballots: tuple[str, ...] = ()  # precincts whose ballot has been created
    active: tuple[str, ...] = ()  # of those, the ones activated for voting


# fmt: off
# --------------------------------------------------------------------------
# Geography. North and South use the ZIP+4 ranges from the project scope's
# test-data table (P1 and P2); the other precincts cover a whole ZIP code.
# --------------------------------------------------------------------------
STATES = (("IA", "Iowa"), ("IL", "Illinois"))

PRECINCTS = (
    PrecinctSpec("north", "Iowa City North (P1)", "IA", "Johnson", "Iowa City",
                 "Iowa City Ward 1", "North Side Recreation Center, 410 N Gilbert St",
                 (("52240-0000", "3000"), ("52241-5000", "9999"))),
    PrecinctSpec("south", "Iowa City South (P2)", "IA", "Johnson", "Iowa City",
                 "Iowa City Ward 2", "Grant Wood Elementary Gym, 1930 Lakeside Dr",
                 (("52240-3001", "9999"), ("52241-0000", "4999"))),
    PrecinctSpec("west", "Iowa City West", "IA", "Johnson", "Iowa City",
                 "Iowa City Ward 1", "West High Commons, 2901 Melrose Ave",
                 (("52246-0000", "9999"),)),
    PrecinctSpec("desmoines", "Des Moines Central", "IA", "Polk", "Des Moines",
                 "Des Moines Ward 3", "Central Library Auditorium, 1000 Grand Ave",
                 (("50309-0000", "9999"),)),
    PrecinctSpec("moline", "Moline Downtown", "IL", "Rock Island", "Moline",
                 "Moline Ward 1", "Moline Public Library, 3210 41st St",
                 (("61265-0000", "9999"),)),
)

# --------------------------------------------------------------------------
# People. Each Voter registers with two fictional ID images and is approved
# by their precinct's Poll Manager (or the Administrator), as in the app.
# --------------------------------------------------------------------------
MANAGERS = (  # login, name, managed precinct
    ("manager", "Casey North", "north"),
    ("manager.south", "Morgan South", "south"),
    ("manager.moline", "Jamie Moline", "moline"),
)

VOTERS = (
    Person("voter", "Avery North", "north", "52240-1001", "101 N Gilbert St", date(1987, 5, 1)),
    Person("riley", "Riley Brooks", "north", "52240-0420", "12 Church St", date(1992, 8, 14)),
    Person("harper", "Harper Lane", "north", "52241-6000", "880 Foster Rd", date(1975, 2, 3)),
    Person("emerson", "Emerson Hale", "north", "52240-2500", "33 Brown St", date(2001, 11, 23)),
    Person("blake", "Blake Turner", "north", "52241-7777", "5 Dubuque St", date(1968, 4, 9)),
    Person("jordan", "Jordan South", "south", "52240-4500", "1930 Lakeside Dr", date(1990, 3, 17)),
    Person("quinn", "Quinn Rivera", "south", "52240-8100", "402 Highland Ave", date(1983, 7, 30)),
    Person("sage", "Sage Patel", "south", "52241-1200", "77 Sycamore St", date(1999, 1, 12)),
    Person("taylor", "Taylor West", "west", "52246-0100", "2901 Melrose Ave", date(1995, 6, 21)),
    Person("rowan", "Rowan Kim", "west", "52246-4400", "18 Sunset St", date(1980, 9, 5)),
    Person("dana", "Dana Ortiz", "desmoines", "50309-2200", "600 Locust St", date(1972, 12, 2)),
    Person("sam", "Sam Moline", "moline", "61265-0100", "1612 5th Ave", date(1988, 10, 10)),
    Person("lee", "Lee Okafor", "moline", "61265-3300", "2401 23rd Ave", date(1979, 5, 28)),
)
SUSPENDED = "blake"  # approved earlier, then suspended by the Administrator

PENDING = (  # registered, waiting for review
    Person("pat", "Pat Newcomer", "north", "52240-1500", "220 Market St", date(1998, 2, 14)),
    Person("morgan.a", "Morgan Applicant", "south", "52240-5200", "9 Ridge Rd", date(1985, 6, 6)),
    Person("chris", "Chris Waiting", "west", "52246-0700", "45 Aber Ave", date(2003, 4, 1)),
)
DENIED = Person("alex.d", "Alex Denied", "south", "52241-2200", "14 Oak Ct", date(1991, 9, 9))
DENIAL_NOTE = "The two documents show different names. Please reapply."

# Created by the Administrator and still waiting to set a password, for the
# "Resend temporary password" demo.
NEW_MANAGER = {
    "name": "Drew Newman", "email": f"drew.newman@{DOMAIN}", "phone": "3195550190",
    "carrier": "VERIZON", "dob": "1986-03-03", "address": "1 Civic Center Plaza",
    "zip_code": "52240", "role_name": "Poll Manager",
}

# --------------------------------------------------------------------------
# Elections, one in each stage. Dates are relative to when the seed runs.
# --------------------------------------------------------------------------
IA_CITY = ("north", "south", "west")
IOWA = ("north", "south", "west", "desmoines")

ELECTIONS = (
    ElectionSpec("primary", "Iowa City Primary Election", -45, -44, IA_CITY, (
        RaceSpec("Mayor of Iowa City", "Mayor", IA_CITY,
                 ("Robin Ellis", "Sam Reed", "Kai Morgan")),
        RaceSpec("City Council Ward 1", "City Council", ("north", "west"),
                 ("Jess Monroe", "Frankie Vale"), "Iowa City Ward 1"),
        RaceSpec("City Council Ward 2", "City Council", ("south",),
                 ("Alex Chen", "Jordan Price"), "Iowa City Ward 2"),
    ), ballots=IA_CITY, active=IA_CITY),
    ElectionSpec("special", "Johnson County Special Election", -3, -1, IA_CITY, (
        RaceSpec("County Supervisor", "County Supervisor", IA_CITY,
                 ("Dana Lake", "Sky Rowan")),
        RaceSpec("County Recorder", "County Recorder", IA_CITY, ("Pat Morales",)),
        RaceSpec("Library Bond Measure", "Ballot Measure", IA_CITY,
                 ("Yes", "No"), term=0),
    ), ballots=IA_CITY, active=IA_CITY),
    ElectionSpec("schoolboard", "Iowa City School Board Election", -1, 13, IA_CITY, (
        RaceSpec("School Board At-Large", "School Board", IA_CITY,
                 ("Jamie Brooks", "Drew Quinn", "Taylor Reese")),
        RaceSpec("City Council Ward 1 Special", "City Council", ("north", "west"),
                 ("Morgan Ash", "Casey Lin"), "Iowa City Ward 1", term=2),
    ), ballots=IA_CITY, active=("north", "south")),  # West awaits activation
    ElectionSpec("moline", "Moline Municipal Election", -1, 6, ("moline",), (
        RaceSpec("Mayor of Moline", "Mayor", ("moline",),
                 ("Avery Sandoval", "Reese Larsen"), "Moline Ward 1"),
    ), ballots=("moline",), active=("moline",)),
    ElectionSpec("general", "Iowa General Election", 20, 21, IOWA, (
        RaceSpec("Governor of Iowa", "Governor", IOWA, ("Jordan Hayes", "Riley Grant")),
        RaceSpec("Des Moines Ward 3 Council", "City Council", ("desmoines",),
                 ("Logan Park", "Cameron Diaz-Wu"), "Des Moines Ward 3"),
    ), ballots=("north",)),  # North awaits activation; the rest await creation
    ElectionSpec("levy", "Iowa City Library Levy Vote", 35, 36,
                 ("north", "south"), ()),  # no races yet
)

PROFILES = {  # candidate: (party, biography, platform)
    "Robin Ellis": ("Independent", "A neighborhood association volunteer and local librarian.", "Expand library hours and improve access to city services."),
    "Sam Reed": ("Nonpartisan", "A small-business owner on the local transportation committee.", "Improve bus frequency and repair sidewalks near schools."),
    "Kai Morgan": ("Green", "An environmental engineer and community garden organizer.", "Plant more street trees and expand composting."),
    "Jess Monroe": ("Independent", "A housing counselor who works with first-time renters.", "Increase affordable housing options."),
    "Frankie Vale": ("Nonpartisan", "A civil engineer who volunteers on neighborhood projects.", "Prioritize street maintenance and drainage."),
    "Alex Chen": ("Nonpartisan", "A nurse and parent-teacher association treasurer.", "Add crossing guards and expand after-school programs."),
    "Jordan Price": ("Independent", "A retired firefighter.", "Improve emergency response times."),
    "Dana Lake": ("Independent", "A former county outreach coordinator.", "Expand access to county health and emergency services."),
    "Sky Rowan": ("Independent", "A local farmer and watershed committee volunteer.", "Improve rural roads and water quality."),
    "Pat Morales": ("Nonpartisan", "The deputy county recorder for eight years.", "Put more county records online."),
    "Jamie Brooks": ("Nonpartisan", "A former elementary teacher and reading tutor.", "Expand literacy tutoring and support new teachers."),
    "Drew Quinn": ("Nonpartisan", "A parent volunteer for after-school activities.", "Improve school transportation."),
    "Taylor Reese": ("Nonpartisan", "A school counselor.", "Add mental health staff in every school."),
    "Morgan Ash": ("Independent", "A small-business owner on Market Street.", "Support local shops and safer bike lanes."),
    "Casey Lin": ("Nonpartisan", "A university staff member and neighborhood captain.", "Improve snow removal and lighting."),
    "Avery Sandoval": ("Independent", "A riverfront business owner.", "Revitalize the downtown riverfront."),
    "Reese Larsen": ("Nonpartisan", "A Moline city planner.", "Repair roads and expand parks."),
    "Jordan Hayes": ("Independent", "A former state auditor.", "Balance the budget and fund rural broadband."),
    "Riley Grant": ("Nonpartisan", "A community college president.", "Expand job training and childcare."),
    "Logan Park": ("Independent", "A Des Moines neighborhood association president.", "Make Grand Avenue safer to cross."),
    "Cameron Diaz-Wu": ("Nonpartisan", "A housing nonprofit director.", "Add downtown housing."),
}

# Past votes: per race, the index of the chosen candidate (None = left
# blank), cycling through these patterns by voter.
PAST_VOTE_PATTERN: tuple[tuple[int | None, ...], ...] = (
    (0, 1, 0), (1, 0, 1), (0, 0, None), (2, 1, 0), (1, None, 1),
)
PAST_NON_VOTERS = {"emerson", "rowan"}  # so turnout is not 100%
# Ballots already cast in the open elections. "voter", "taylor" and "sam"
# are left to vote live (Taylor's West ballot must be activated first).
OPEN_VOTES: dict[str, dict[str, tuple[int | None, ...]]] = {
    "schoolboard": {"riley": (0, 1), "harper": (1, 0), "jordan": (0,), "quinn": (2,)},
    "moline": {"lee": (1,)},
}
# Morgan already declared South in the special election; Casey (North) and
# the Administrator (West, which has no Poll Manager) still have to.
SPECIAL_DECLARED = ("south",)
# fmt: on


def _id_image(name: str, kind: str, number: str) -> bytes:
    """A visibly fictional ID card image, using a made-up number format."""
    from PIL import Image, ImageDraw, ImageFont

    title, body = ImageFont.load_default(26), ImageFont.load_default(22)
    image = Image.new("RGB", (640, 400), (238, 242, 248))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 639, 70), fill=(30, 64, 140))
    draw.text((20, 20), f"DEMO {kind.upper()} - NOT REAL", fill="white", font=title)
    draw.rectangle((24, 100, 184, 300), outline=(120, 130, 150), width=3)
    draw.text((62, 186), "PHOTO", fill=(120, 130, 150), font=body)
    lines = (f"Name: {name}", f"Number: {number}", "Issued by: Elections Center Demo")
    for row, text in enumerate(lines):
        draw.text((210, 120 + row * 45), text, fill=(20, 20, 20), font=body)
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


@contextmanager
def _quiet_notifications() -> Iterator[None]:
    """Seeding must not send real email or SMS to the fictional accounts."""
    from services.external.gmail import GmailService
    from services.external.messaging.smsService import SMSService

    saved = GmailService.send_email, SMSService.send_sms
    setattr(GmailService, "send_email", lambda self, email: None)
    setattr(SMSService, "send_sms", lambda self, sms: None)
    try:
        yield
    finally:
        setattr(GmailService, "send_email", saved[0])
        setattr(SMSService, "send_sms", saved[1])


def _id(value: int | None) -> int:
    assert value is not None, "a saved record has an ID"
    return value


class DemoBuilder:
    def __init__(self) -> None:
        from models.precincts.rules import database_now

        self.now = database_now().replace(microsecond=0)
        self.password_hash = tables.User.hash_for_storage(DEMO_PASSWORD)
        self.role_ids: dict[str, int] = {}
        self.city_ids: dict[str, int] = {}
        self.ward_ids: dict[str, int] = {}
        self.precinct_ids: dict[str, int] = {}
        self.users: dict[str, int] = {}
        self.managers: dict[str, int] = {}  # precinct key -> its Poll Manager
        self.tokens: list[str] = []
        self.elections: dict[str, int] = {}
        self.races: dict[str, list[tuple[RaceSpec, int, list[int]]]] = {}

    def token(self, user_id: int) -> str:
        """A session for acting as this user through the services."""
        from services.security.session import create_session

        token = create_session(user_id)
        self.tokens.append(token)
        return token

    def admin(self) -> None:
        tables.Account.bootstrap(ADMIN_EMAIL, self.password_hash, "Alex Admin")
        self.users["admin"] = DBService.execute(
            select(tables.User.user_id).where(col(tables.User.email) == ADMIN_EMAIL)
        ).one()
        self.admin_token = self.token(self.users["admin"])
        self.role_ids = dict(
            DBService.execute(select(tables.Role.role_name, tables.Role.role_id)).all()
        )

    def geography(self) -> None:
        from models.precincts import ZipCoverage, parse_zip_range

        states: dict[str, int] = {}
        counties: dict[tuple[str, str], int] = {}
        for code, name in STATES:
            state = DBService.execute(tables.State(state_code=code, state_name=name))
            states[code] = _id(state.state_id)
        for spec in PRECINCTS:
            county_key = (spec.state, spec.county)
            if county_key not in counties:
                county = DBService.execute(
                    tables.County(state_id=states[spec.state], county_name=spec.county)
                )
                counties[county_key] = _id(county.county_id)
            if spec.city not in self.city_ids:
                city = DBService.execute(
                    tables.City(county_id=counties[county_key], city_name=spec.city)
                )
                self.city_ids[spec.city] = _id(city.city_id)
            city_id = self.city_ids[spec.city]
            if spec.ward not in self.ward_ids:
                ward = DBService.execute(
                    tables.Constituency(city_id=city_id, constituency_name=spec.ward)
                )
                self.ward_ids[spec.ward] = _id(ward.constituency_id)
            precinct = DBService.execute(
                tables.Precinct(
                    city_id=city_id,
                    constituency_id=self.ward_ids[spec.ward],
                    precinct_name=spec.name,
                )
            )
            precinct_id = _id(precinct.precinct_id)
            self.precinct_ids[spec.key] = precinct_id
            county_slug = spec.county.lower().replace(" ", "")
            DBService.execute(
                tables.PrecinctProfile(
                    precinct_id=precinct_id,
                    polling_location=spec.location,
                    office_name=f"{spec.county} County Elections Office",
                    office_phone="(319) 555-0100",
                    office_email=f"elections.{county_slug}@{DOMAIN}",
                    office_mailing_address=f"PO Box 100, {spec.city}",
                )
            )
            for start, end in spec.coverage:
                ZipCoverage.add(
                    precinct_id,
                    parse_zip_range(start, end),
                    actor_user_id=self.users["admin"],
                )

    def poll_managers(self) -> None:
        from models.precincts import assign_manager

        for login, name, precinct in MANAGERS:
            account = tables.Account.create(
                session_token=self.admin_token,
                role_id=self.role_ids["Poll Manager"],
                account_status="Approved",
            )
            user_id = _id(account.user_id)
            tables.User.create(
                user_id=user_id,
                email=f"{login}@{DOMAIN}",
                password_hash=self.password_hash,
                name=name,
                carrier="Other",
            )
            assign_manager(
                self.precinct_ids[precinct], user_id, actor_user_id=self.users["admin"]
            )
            self.users[login] = user_id
            self.managers[precinct] = user_id

    def register(self, person: Person, index: int) -> int:
        """Register like the public signup form: Pending, with two ID images."""
        from models.precincts import assign_voter
        from services.internal.documentStorage import UploadedDocument, stage_documents

        zip_code, plus4 = person.zip_plus4.split("-")
        documents = stage_documents(
            [
                UploadedDocument(
                    _id_image(person.name, "driver license", f"DL-DEMO-{index:05d}")
                ),
                UploadedDocument(
                    _id_image(person.name, "passport", f"PP-X{index:04d}-DEMO")
                ),
            ]
        )
        account = tables.Account.create(
            role_id=self.role_ids["Voter"],
            account_status="Pending",
            documents=documents,
        )
        user_id = _id(account.user_id)
        tables.User.create(
            user_id=user_id,
            email=f"{person.login}@{DOMAIN}",
            password_hash=self.password_hash,
            name=person.name,
            phone=f"319555{1000 + index:04d}",
            carrier="VERIZON",
            dob=person.dob,
        )
        city = next(spec.city for spec in PRECINCTS if spec.key == person.precinct)
        tables.Address.create(
            user_id=user_id,
            city_id=self.city_ids[city],
            street=person.street,
            zip_code=zip_code,
            zip_plus4=plus4,
        )
        assign_voter(user_id, actor_user_id=user_id)
        self.users[person.login] = user_id
        return user_id

    def decide(
        self, user_id: int, decision: str, reviewer: int, notes: str = ""
    ) -> None:
        from services.internal.profileReviewService import decide_request

        request = tables.ProfileRequest.get_by_applicant_id(user_id)
        assert request is not None
        decide_request(_id(request.request_id), decision, notes, self.token(reviewer))

    def voters(self) -> None:
        for index, person in enumerate(VOTERS, start=1):
            user_id = self.register(person, index)
            reviewer = self.managers.get(person.precinct, self.users["admin"])
            self.decide(user_id, "Approve", reviewer)

    def elections_(self) -> None:
        for spec in ELECTIONS:
            start = self.now + timedelta(days=spec.start_day)
            end = self.now + timedelta(days=spec.end_day)
            if spec.start_day > 0:
                status = "Scheduled"
            else:
                status = "Open" if spec.end_day > 0 else "Closed"
            election = DBService.execute(
                tables.Election(
                    name=spec.name,
                    start_date=start,
                    end_date=end,
                    election_status=status,
                    created_by=self.users["admin"],
                )
            )
            election_id = _id(election.election_id)
            self.elections[spec.key] = election_id
            for key in spec.precincts:
                DBService.execute(
                    tables.ElectionPrecinct(
                        election_id=election_id, precinct_id=self.precinct_ids[key]
                    )
                )
            self.races[spec.key] = [
                self._race(election_id, order, race)
                for order, race in enumerate(spec.races)
            ]
            for key in spec.ballots:
                active = key in spec.active
                DBService.execute(
                    tables.Ballot(
                        election_id=election_id,
                        precinct_id=self.precinct_ids[key],
                        activation_start=start if active else None,
                        activation_end=end if active else None,
                    )
                )

    def _race(
        self, election_id: int, order: int, spec: RaceSpec
    ) -> tuple[RaceSpec, int, list[int]]:
        race = DBService.execute(
            tables.Race(
                election_id=election_id,
                name=spec.name,
                display_order=order,
                office_name=spec.office,
                constituency_id=self.ward_ids[spec.ward] if spec.ward else None,
                term_length_years=spec.term or None,
                unopposed=len(spec.candidates) == 1,
            )
        )
        race_id = _id(race.race_id)
        candidate_ids = []
        for position, name in enumerate(spec.candidates):
            party, biography, platform = PROFILES.get(name, (None, None, None))
            candidate = DBService.execute(
                tables.Candidate(
                    race_id=race_id,
                    name=name,
                    display_order=position,
                    party_affiliation=party,
                    biography=biography,
                    platform_summary=platform,
                )
            )
            candidate_ids.append(_id(candidate.candidate_id))
        for key in spec.precincts:
            DBService.execute(
                tables.RaceApplicability(
                    election_id=election_id,
                    precinct_id=self.precinct_ids[key],
                    race_id=race_id,
                )
            )
        return spec, race_id, candidate_ids

    def _choices(
        self, election: str, precinct: str, picks: tuple[int | None, ...]
    ) -> dict[int, int | None]:
        """Candidate ID (or None for blank) per race on this precinct's ballot."""
        on_ballot = [
            (race_id, candidates)
            for race, race_id, candidates in self.races[election]
            if precinct in race.precincts
        ]
        padded = picks + (None,) * len(on_ballot)
        return {
            race_id: None if pick is None else candidates[pick % len(candidates)]
            for (race_id, candidates), pick in zip(on_ballot, padded)
        }

    def past_votes(self, election: str) -> None:
        """Votes in an election that has ended, recorded as casting would."""
        from models.auditing.audit_action import AuditAction
        from models.auditing.precinct_audit import record_precinct_event
        from models.elections.results import PrecinctTally

        spec = next(item for item in ELECTIONS if item.key == election)
        election_id = self.elections[election]
        position: dict[str, int] = {}
        for person in VOTERS:
            if person.login in PAST_NON_VOTERS or person.precinct not in spec.precincts:
                continue
            slot = position.get(person.precinct, 0)
            position[person.precinct] = slot + 1
            pattern = PAST_VOTE_PATTERN[
                (slot + spec.start_day) % len(PAST_VOTE_PATTERN)
            ]
            user_id = self.users[person.login]
            precinct_id = self.precinct_ids[person.precinct]
            choices = self._choices(election, person.precinct, pattern)
            for candidate_id in choices.values():
                if candidate_id is not None:
                    tables.Candidate.increment_vote_count(candidate_id)
                    PrecinctTally.increment(election_id, precinct_id, candidate_id)
            DBService.execute(
                tables.ElectionParticipation(election_id=election_id, user_id=user_id)
            )
            record_precinct_event(
                AuditAction.VOTE_CAST,
                actor_user_id=user_id,
                affected_user_id=user_id,
                row_id=election_id,
                summary="ballot cast",
            )

    def open_votes(self) -> None:
        """Cast through the voting service, like a voter submitting a ballot."""
        from services.internal.votingService import ABSTAIN, RACE_PREFIX, cast_vote

        precinct_of = {person.login: person.precinct for person in VOTERS}
        for election, ballots in OPEN_VOTES.items():
            for login, picks in ballots.items():
                choices = self._choices(election, precinct_of[login], picks)
                form = {
                    f"{RACE_PREFIX}{race_id}": (
                        ABSTAIN if choice is None else str(choice)
                    )
                    for race_id, choice in choices.items()
                }
                cast_vote(self.users[login], self.elections[election], form)

    def declarations(self) -> None:
        """The primary is fully declared (public results); the special is not."""
        from services.internal.resultsService import declare_precinct

        for key in IA_CITY:
            declarer = self.managers.get(key, self.users["admin"])
            declare_precinct(
                declarer, self.elections["primary"], self.precinct_ids[key]
            )
        for key in SPECIAL_DECLARED:
            declare_precinct(
                self.managers[key], self.elections["special"], self.precinct_ids[key]
            )

    def other_accounts(self) -> None:
        """Pending, denied, suspended and awaiting-password-setup accounts."""
        from services.internal.accountService import create_account

        offset = len(VOTERS) + 1
        for index, person in enumerate(PENDING, start=offset):
            self.register(person, index)
        denied = self.register(DENIED, offset + len(PENDING))
        self.decide(denied, "Deny", self.managers["south"], DENIAL_NOTE)
        account = tables.Account.get_by_id(self.users[SUSPENDED])
        assert account is not None
        account.update(session_token=self.admin_token, account_status="Suspended")
        create_account(NEW_MANAGER, self.admin_token)

    def build(self) -> None:
        from models.precincts import snapshot_started
        from services.security.session import revoke_session

        self.admin()
        self.geography()
        self.poll_managers()
        self.voters()
        self.elections_()
        snapshot_started()  # fix who may vote in each election that has started
        self.past_votes("primary")
        self.past_votes("special")
        self.open_votes()
        self.declarations()
        self.other_accounts()
        for token in self.tokens:
            revoke_session(token)


def seed_demo() -> bool:
    """Seed an empty schema; returns False if it already holds elections."""
    with DBService.transaction() as session:
        if session.exec(select(tables.Election.election_id)).first() is not None:
            return False
        has_geography = session.exec(select(tables.State.state_id)).first()
    if has_geography is not None:
        raise ValueError(
            "The schema already has geography. Run "
            "'python -m db.initdb --reset -y' before seeding the demo."
        )
    with _quiet_notifications(), DBService.transaction() as session:
        # Lock a seeded role so simultaneous runs cannot both seed.
        session.exec(
            select(tables.Role.role_id)
            .where(col(tables.Role.role_name) == "Administrator")
            .with_for_update()
        ).one()
        if session.exec(select(tables.Election.election_id)).first() is not None:
            return False
        DemoBuilder().build()
    return True


DEMO_GUIDE = """Seeded {schema}. Every demo account's password is: {password}
(If .env bootstraps a different Administrator, that account keeps its password.)

Administrator  admin@{domain}
  - Election results > Iowa City Primary Election: published results
  - Declare precinct results: Iowa City West in the Johnson County Special
    Election has no Poll Manager, so the Administrator declares it
  - Ballots: activate Iowa City West's School Board ballot so Taylor can vote,
    and create the Iowa General Election ballots (South, West, Des Moines)
  - Elections > Iowa City Library Levy Vote: add its first race
  - User accounts: Drew Newman (Poll Manager) still has to set a password
    (resend credentials); Blake Turner is suspended; Alex Denied was denied

Poll Manager   manager@{domain}   (Casey North, Iowa City North)
  - User accounts > Pending: review Pat Newcomer's ID documents
  - Declare precinct results: Johnson County Special Election, North
  - Ballots: activate North's Iowa General Election ballot
  Also: manager.south@{domain} (Morgan South), manager.moline@{domain} (Illinois)

Voters (each one's Home page shows their ballot status per election)
  voter@{domain}: Avery North can vote in the School Board election, which
    includes the North/West-only Ward 1 race, and see candidate profiles
  taylor@{domain}: Taylor West's ballot shows "Not open" until activated
  sam@{domain}: Sam Moline (Illinois) can vote in the Moline election
  jordan@{domain}: Jordan South has already voted
  blake@{domain}: suspended, cannot sign in"""


def main() -> int:
    """Seed the selected schema and print the demo logins."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "schema",
        nargs="?",
        help="Database to seed (default: use project .env settings)",
    )
    args = parser.parse_args()

    if args.schema is not None:
        os.environ["DB_SCHEMA"] = args.schema
    try:
        config = read_config(env_file_only=args.schema is None)
        schema = config["DB_SCHEMA"]
        os.environ.update(config)
        created = seed_demo()
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    except IntegrityError:
        parser.exit(
            1,
            "Demo data conflicts with existing records. Run "
            "'python -m db.initdb --reset -y' first. No rows were committed.\n",
        )
    except SQLAlchemyError as error:
        if (
            isinstance(error, OperationalError)
            and error.orig is not None
            and error.orig.args[:1] == (MYSQL_UNKNOWN_DATABASE,)
        ):
            parser.exit(
                1,
                f"Schema {schema!r} does not exist on the configured MySQL server. "
                "Check DB_HOST, DB_PORT, and the schema name.\n",
            )
        parser.exit(
            1,
            "Could not seed the demo. Check database settings and "
            "run db.initdb for the selected schema first.\n",
        )

    if not created:
        print(
            f"{schema} already has elections; nothing was seeded. For a fresh "
            "demo run 'python -m db.initdb --reset -y', "
            "'python -m db.initdb --insert', then this script again."
        )
        return 0
    print(DEMO_GUIDE.format(schema=schema, password=DEMO_PASSWORD, domain=DOMAIN))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
