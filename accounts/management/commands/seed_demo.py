"""Populate the Django database with the fictional Elections Center demo world."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from io import BytesIO
from typing import Any, Iterator

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from PIL import Image, ImageDraw, ImageFont

from accounts.models import Account, AccountRole, AccountStatus, ProfileRequest
from accounts.services import (
    change_status,
    create_managed_account,
    decide_profile_request,
    register_voter,
)
from auditing.models import AuditAction, AuditEvent
from elections.models import (
    Ballot,
    Candidate,
    Election,
    ElectionPrecinct,
    ElectionStatus,
    Race,
    RaceApplicability,
)
from elections.services import snapshot_started_elections
from geography.models import (
    City,
    County,
    ElectoralConstituency,
    Precinct,
    PrecinctProfile,
    State,
)
from geography.services import add_zip_coverage, assign_precinct_manager, parse_zip_range
from voting.models import ElectionParticipation, PrecinctTally
from voting.services import ABSTAIN, RACE_PREFIX, cast_vote, declare_precinct_results

DOMAIN = "example.com"
DEMO_PASSWORD = "password"
ADMIN_EMAIL = f"admin@{DOMAIN}"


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
    start_day: int
    end_day: int
    precincts: tuple[str, ...]
    races: tuple[RaceSpec, ...]
    ballots: tuple[str, ...] = ()
    active: tuple[str, ...] = ()


STATES = (("IA", "Iowa"), ("IL", "Illinois"))

PRECINCTS = (
    PrecinctSpec(
        "north",
        "Iowa City North (P1)",
        "IA",
        "Johnson",
        "Iowa City",
        "Iowa City Ward 1",
        "North Side Recreation Center, 410 N Gilbert St",
        (("52240-0000", "3000"), ("52241-5000", "9999")),
    ),
    PrecinctSpec(
        "south",
        "Iowa City South (P2)",
        "IA",
        "Johnson",
        "Iowa City",
        "Iowa City Ward 2",
        "Grant Wood Elementary Gym, 1930 Lakeside Dr",
        (("52240-3001", "9999"), ("52241-0000", "4999")),
    ),
    PrecinctSpec(
        "west",
        "Iowa City West",
        "IA",
        "Johnson",
        "Iowa City",
        "Iowa City Ward 1",
        "West High Commons, 2901 Melrose Ave",
        (("52246-0000", "9999"),),
    ),
    PrecinctSpec(
        "desmoines",
        "Des Moines Central",
        "IA",
        "Polk",
        "Des Moines",
        "Des Moines Ward 3",
        "Central Library Auditorium, 1000 Grand Ave",
        (("50309-0000", "9999"),),
    ),
    PrecinctSpec(
        "moline",
        "Moline Downtown",
        "IL",
        "Rock Island",
        "Moline",
        "Moline Ward 1",
        "Moline Public Library, 3210 41st St",
        (("61265-0000", "9999"),),
    ),
)

MANAGERS = (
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
SUSPENDED = "blake"

PENDING = (
    Person("pat", "Pat Newcomer", "north", "52240-1500", "220 Market St", date(1998, 2, 14)),
    Person("morgan.a", "Morgan Applicant", "south", "52240-5200", "9 Ridge Rd", date(1985, 6, 6)),
    Person("chris", "Chris Waiting", "west", "52246-0700", "45 Aber Ave", date(2003, 4, 1)),
)
DENIED = Person("alex.d", "Alex Denied", "south", "52241-2200", "14 Oak Ct", date(1991, 9, 9))
DENIAL_NOTE = "The two documents show different names. Please reapply."

NEW_MANAGER = {
    "name": "Drew Newman",
    "email": f"drew.newman@{DOMAIN}",
    "phone": "3195550190",
    "carrier": "VERIZON",
    "dob": "1986-03-03",
    "address": "1 Civic Center Plaza",
    "zip_code": "52240",
    "role_name": "Poll Manager",
}

IA_CITY = ("north", "south", "west")
IOWA = ("north", "south", "west", "desmoines")

ELECTIONS = (
    ElectionSpec(
        "primary",
        "Iowa City Primary Election",
        -45,
        -44,
        IA_CITY,
        (
            RaceSpec("Mayor of Iowa City", "Mayor", IA_CITY, ("Robin Ellis", "Sam Reed", "Kai Morgan")),
            RaceSpec("City Council Ward 1", "City Council", ("north", "west"), ("Jess Monroe", "Frankie Vale"), "Iowa City Ward 1"),
            RaceSpec("City Council Ward 2", "City Council", ("south",), ("Alex Chen", "Jordan Price"), "Iowa City Ward 2"),
        ),
        ballots=IA_CITY,
        active=IA_CITY,
    ),
    ElectionSpec(
        "special",
        "Johnson County Special Election",
        -3,
        -1,
        IA_CITY,
        (
            RaceSpec("County Supervisor", "County Supervisor", IA_CITY, ("Dana Lake", "Sky Rowan")),
            RaceSpec("County Recorder", "County Recorder", IA_CITY, ("Pat Morales",)),
            RaceSpec("Library Bond Measure", "Ballot Measure", IA_CITY, ("Yes", "No"), term=0),
        ),
        ballots=IA_CITY,
        active=IA_CITY,
    ),
    ElectionSpec(
        "schoolboard",
        "Iowa City School Board Election",
        -1,
        13,
        IA_CITY,
        (
            RaceSpec("School Board At-Large", "School Board", IA_CITY, ("Jamie Brooks", "Drew Quinn", "Taylor Reese")),
            RaceSpec("City Council Ward 1 Special", "City Council", ("north", "west"), ("Morgan Ash", "Casey Lin"), "Iowa City Ward 1", term=2),
        ),
        ballots=IA_CITY,
        active=("north", "south"),
    ),
    ElectionSpec(
        "moline",
        "Moline Municipal Election",
        -1,
        6,
        ("moline",),
        (RaceSpec("Mayor of Moline", "Mayor", ("moline",), ("Avery Sandoval", "Reese Larsen"), "Moline Ward 1"),),
        ballots=("moline",),
        active=("moline",),
    ),
    ElectionSpec(
        "general",
        "Iowa General Election",
        20,
        21,
        IOWA,
        (
            RaceSpec("Governor of Iowa", "Governor", IOWA, ("Jordan Hayes", "Riley Grant")),
            RaceSpec("Des Moines Ward 3 Council", "City Council", ("desmoines",), ("Logan Park", "Cameron Diaz-Wu"), "Des Moines Ward 3"),
        ),
        ballots=("north",),
    ),
    ElectionSpec("levy", "Iowa City Library Levy Vote", 35, 36, ("north", "south"), ()),
)

PROFILES = {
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

PAST_VOTE_PATTERN: tuple[tuple[int | None, ...], ...] = (
    (0, 1, 0),
    (1, 0, 1),
    (0, 0, None),
    (2, 1, 0),
    (1, None, 1),
)
PAST_NON_VOTERS = {"emerson", "rowan"}
OPEN_VOTES: dict[str, dict[str, tuple[int | None, ...]]] = {
    "schoolboard": {"riley": (0, 1), "harper": (1, 0), "jordan": (0,), "quinn": (2,)},
    "moline": {"lee": (1,)},
}
SPECIAL_DECLARED = ("south",)


def _id_image(name: str, kind: str, number: str) -> bytes:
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
    """Suppress outbound SMTP/SMS calls while seeding demo data."""
    import accounts.services as acc_svc
    import common.messaging as msg_mod
    import voting.services as vot_svc

    orig_msg_email = msg_mod.send_email_safe
    orig_msg_sms = msg_mod.send_sms_safe
    orig_acc_email = getattr(acc_svc, "send_email_safe", None)
    orig_acc_sms = getattr(acc_svc, "send_sms_safe", None)
    orig_vot_email = getattr(vot_svc, "send_email_safe", None)

    noop_email = lambda *a, **kw: True
    noop_sms = lambda *a, **kw: True

    msg_mod.send_email_safe = noop_email
    msg_mod.send_sms_safe = noop_sms
    if orig_acc_email is not None:
        acc_svc.send_email_safe = noop_email
    if orig_acc_sms is not None:
        acc_svc.send_sms_safe = noop_sms
    if orig_vot_email is not None:
        vot_svc.send_email_safe = noop_email
    try:
        yield
    finally:
        msg_mod.send_email_safe = orig_msg_email
        msg_mod.send_sms_safe = orig_msg_sms
        if orig_acc_email is not None:
            acc_svc.send_email_safe = orig_acc_email
        if orig_acc_sms is not None:
            acc_svc.send_sms_safe = orig_acc_sms
        if orig_vot_email is not None:
            vot_svc.send_email_safe = orig_vot_email


class DemoBuilder:
    def __init__(self) -> None:
        self.now = timezone.now().replace(microsecond=0)
        self.admin_user: Account | None = None
        self.city_ids: dict[str, int] = {}
        self.ward_ids: dict[str, int] = {}
        self.precincts: dict[str, Precinct] = {}
        self.users: dict[str, Account] = {}
        self.managers: dict[str, Account] = {}
        self.elections: dict[str, Election] = {}
        self.races: dict[str, list[tuple[RaceSpec, int, list[int]]]] = {}

    def admin(self) -> None:
        user, created = Account.objects.get_or_create(
            email=ADMIN_EMAIL,
            defaults={
                "name": "Alex Admin",
                "role": AccountRole.ADMINISTRATOR,
                "account_status": AccountStatus.APPROVED,
                "carrier": "Other",
                "is_staff": True,
                "is_superuser": True,
                "is_active": True,
            },
        )
        if created:
            user.set_password(DEMO_PASSWORD)
            user.save()
        self.admin_user = user
        self.users["admin"] = user

    def geography(self) -> None:
        assert self.admin_user is not None
        states: dict[str, State] = {}
        counties: dict[tuple[str, str], County] = {}
        for code, name in STATES:
            states[code] = State.objects.create(state_code=code, state_name=name)
        for spec in PRECINCTS:
            county_key = (spec.state, spec.county)
            if county_key not in counties:
                counties[county_key] = County.objects.create(
                    state=states[spec.state], county_name=spec.county
                )
            if spec.city not in self.city_ids:
                city = City.objects.create(
                    county=counties[county_key], city_name=spec.city
                )
                self.city_ids[spec.city] = city.pk
            city_id = self.city_ids[spec.city]
            if spec.ward not in self.ward_ids:
                ward = ElectoralConstituency.objects.create(
                    city_id=city_id, constituency_name=spec.ward
                )
                self.ward_ids[spec.ward] = ward.pk
            precinct = Precinct.objects.create(
                city_id=city_id,
                constituency_id=self.ward_ids[spec.ward],
                precinct_name=spec.name,
            )
            self.precincts[spec.key] = precinct
            county_slug = spec.county.lower().replace(" ", "")
            PrecinctProfile.objects.create(
                precinct=precinct,
                polling_location=spec.location,
                office_name=f"{spec.county} County Elections Office",
                office_phone="(319) 555-0100",
                office_email=f"elections.{county_slug}@{DOMAIN}",
                office_mailing_address=f"PO Box 100, {spec.city}",
            )
            for start, end in spec.coverage:
                add_zip_coverage(
                    precinct.pk,
                    parse_zip_range(start, end),
                    actor_user_id=self.admin_user.pk,
                )

    def poll_managers(self) -> None:
        assert self.admin_user is not None
        for login, name, precinct_key in MANAGERS:
            account = Account(
                email=f"{login}@{DOMAIN}",
                name=name,
                role=AccountRole.POLL_MANAGER,
                account_status=AccountStatus.APPROVED,
                carrier="Other",
                must_change_password=False,
                is_active=True,
            )
            account.set_password(DEMO_PASSWORD)
            account.save()
            AuditEvent.log(
                action=AuditAction.ACCOUNT_CREATED,
                actor_user_id=self.admin_user.pk,
                affected_user_id=account.pk,
                table_name="account",
                row_id=account.pk,
                summary="Seeded poll manager",
            )
            assign_precinct_manager(
                self.precincts[precinct_key].pk,
                account.pk,
                actor_user_id=self.admin_user.pk,
            )
            account.refresh_from_db()
            self.users[login] = account
            self.managers[precinct_key] = account

    def register(self, person: Person, index: int) -> Account:
        zip_code, plus4 = person.zip_plus4.split("-")
        city = next(spec.city for spec in PRECINCTS if spec.key == person.precinct)
        files = [
            SimpleUploadedFile(
                "license.png",
                _id_image(person.name, "driver license", f"DL-DEMO-{index:05d}"),
                content_type="image/png",
            ),
            SimpleUploadedFile(
                "passport.png",
                _id_image(person.name, "passport", f"PP-X{index:04d}-DEMO"),
                content_type="image/png",
            ),
        ]
        account = register_voter(
            {
                "name": person.name,
                "email": f"{person.login}@{DOMAIN}",
                "phone": f"319555{1000 + index:04d}",
                "carrier": "VERIZON",
                "dob": person.dob.isoformat(),
                "street": person.street,
                "zip_code": zip_code,
                "zip_plus4": plus4,
                "city_id": self.city_ids[city],
                "password": DEMO_PASSWORD,
                "confirm_password": DEMO_PASSWORD,
            },
            files,
        )
        self.users[person.login] = account
        return account

    def decide(self, account: Account, decision: str, reviewer: Account, notes: str = "") -> None:
        req = ProfileRequest.objects.get(applicant=account)
        decide_profile_request(reviewer, req.pk, decision, notes)

    def voters(self) -> None:
        assert self.admin_user is not None
        for index, person in enumerate(VOTERS, start=1):
            account = self.register(person, index)
            reviewer = self.managers.get(person.precinct, self.admin_user)
            self.decide(account, "Approve", reviewer)

    def elections_(self) -> None:
        assert self.admin_user is not None
        for spec in ELECTIONS:
            start = self.now + timedelta(days=spec.start_day)
            end = self.now + timedelta(days=spec.end_day)
            if spec.start_day > 0:
                status = ElectionStatus.SCHEDULED
            else:
                status = ElectionStatus.OPEN if spec.end_day > 0 else ElectionStatus.CLOSED
            election = Election.objects.create(
                name=spec.name,
                start_date=start,
                end_date=end,
                election_status=status,
                created_by=self.admin_user,
            )
            self.elections[spec.key] = election
            for key in spec.precincts:
                ElectionPrecinct.objects.create(
                    election=election, precinct=self.precincts[key]
                )
            self.races[spec.key] = [
                self._race(election, order, race)
                for order, race in enumerate(spec.races)
            ]
            for key in spec.ballots:
                active = key in spec.active
                Ballot.objects.create(
                    election=election,
                    precinct=self.precincts[key],
                    activation_start=start if active else None,
                    activation_end=end if active else None,
                )

    def _race(
        self, election: Election, order: int, spec: RaceSpec
    ) -> tuple[RaceSpec, int, list[int]]:
        race = Race.objects.create(
            election=election,
            name=spec.name,
            display_order=order,
            office_name=spec.office,
            constituency_id=self.ward_ids[spec.ward] if spec.ward else None,
            term_length_years=spec.term or None,
            unopposed=len(spec.candidates) == 1,
        )
        candidate_ids = []
        for position, name in enumerate(spec.candidates):
            party, biography, platform = PROFILES.get(name, (None, None, None))
            cand = Candidate.objects.create(
                race=race,
                name=name,
                display_order=position,
                party_affiliation=party,
                biography=biography,
                platform_summary=platform,
            )
            candidate_ids.append(cand.pk)
        for key in spec.precincts:
            RaceApplicability.objects.create(
                election=election, precinct=self.precincts[key], race=race
            )
        return spec, race.pk, candidate_ids

    def _choices(
        self, election_key: str, precinct_key: str, picks: tuple[int | None, ...]
    ) -> dict[int, int | None]:
        on_ballot = [
            (race_id, candidates)
            for race, race_id, candidates in self.races[election_key]
            if precinct_key in race.precincts
        ]
        padded = picks + (None,) * len(on_ballot)
        return {
            race_id: None if pick is None else candidates[pick % len(candidates)]
            for (race_id, candidates), pick in zip(on_ballot, padded)
        }

    def past_votes(self, election_key: str) -> None:
        spec = next(item for item in ELECTIONS if item.key == election_key)
        election = self.elections[election_key]
        position: dict[str, int] = {}
        for person in VOTERS:
            if person.login in PAST_NON_VOTERS or person.precinct not in spec.precincts:
                continue
            slot = position.get(person.precinct, 0)
            position[person.precinct] = slot + 1
            pattern = PAST_VOTE_PATTERN[
                (slot + spec.start_day) % len(PAST_VOTE_PATTERN)
            ]
            voter = self.users[person.login]
            precinct = self.precincts[person.precinct]
            choices = self._choices(election_key, person.precinct, pattern)
            for candidate_id in choices.values():
                if candidate_id is not None:
                    Candidate.objects.filter(pk=candidate_id).update(
                        vote_count=F("vote_count") + 1
                    )
                    tally, _ = PrecinctTally.objects.get_or_create(
                        election=election,
                        precinct=precinct,
                        candidate_id=candidate_id,
                        defaults={"vote_count": 0},
                    )
                    PrecinctTally.objects.filter(pk=tally.pk).update(
                        vote_count=F("vote_count") + 1
                    )
            ElectionParticipation.objects.create(election=election, user=voter)
            AuditEvent.log(
                action=AuditAction.VOTE_CAST,
                actor_user_id=voter.pk,
                affected_user_id=voter.pk,
                table_name="election",
                row_id=election.pk,
                summary="ballot cast",
            )

    def open_votes(self) -> None:
        precinct_of = {person.login: person.precinct for person in VOTERS}
        for election_key, ballots in OPEN_VOTES.items():
            for login, picks in ballots.items():
                choices = self._choices(election_key, precinct_of[login], picks)
                form: dict[str, Any] = {
                    f"{RACE_PREFIX}{race_id}": (
                        ABSTAIN if choice is None else str(choice)
                    )
                    for race_id, choice in choices.items()
                }
                voter = Account.objects.get(pk=self.users[login].pk)
                cast_vote(voter, self.elections[election_key].pk, form)

    def declarations(self) -> None:
        assert self.admin_user is not None
        for key in IA_CITY:
            declarer = self.managers.get(key, self.admin_user)
            declare_precinct_results(
                declarer, self.elections["primary"].pk, self.precincts[key].pk
            )
        for key in SPECIAL_DECLARED:
            declare_precinct_results(
                self.managers[key],
                self.elections["special"].pk,
                self.precincts[key].pk,
            )

    def other_accounts(self) -> None:
        assert self.admin_user is not None
        offset = len(VOTERS) + 1
        for index, person in enumerate(PENDING, start=offset):
            self.register(person, index)
        denied = self.register(DENIED, offset + len(PENDING))
        self.decide(denied, "Deny", self.managers["south"], DENIAL_NOTE)
        change_status(self.admin_user, self.users[SUSPENDED].pk, AccountStatus.SUSPENDED)
        create_managed_account(self.admin_user, NEW_MANAGER)

    def build(self) -> None:
        self.admin()
        self.geography()
        self.poll_managers()
        self.voters()
        self.elections_()
        snapshot_started_elections()
        self.past_votes("primary")
        self.past_votes("special")
        self.open_votes()
        self.declarations()
        self.other_accounts()


DEMO_GUIDE = f"""Seeded demo database. Every demo account's password is: {DEMO_PASSWORD}

Administrator:  admin@{DOMAIN}
Poll Managers:  manager@{DOMAIN} (North), manager.south@{DOMAIN} (South), manager.moline@{DOMAIN} (Moline)
Pending setup:  drew.newman@{DOMAIN} (must change password)
Voters:         voter@{DOMAIN} (can vote School Board), taylor@{DOMAIN} (West unactivated),
                sam@{DOMAIN} (Moline can vote), jordan@{DOMAIN} (already voted), blake@{DOMAIN} (Suspended)
Pending review: pat@{DOMAIN}, morgan.a@{DOMAIN}, chris@{DOMAIN}
Denied:         alex.d@{DOMAIN}"""


class Command(BaseCommand):
    help = "Populate the database with the Elections Center demo world."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--force",
            action="store_true",
            help="Skip if elections exist unless reset externally.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if Election.objects.exists():
            self.stdout.write("Database already has elections; skipping demo seed.")
            return
        if State.objects.exists():
            self.stderr.write("Database already has geography; reset DB before seeding.")
            return
        with _quiet_notifications(), transaction.atomic():
            DemoBuilder().build()
        self.stdout.write(self.style.SUCCESS(DEMO_GUIDE))
