"""Populate an initialized database with fictional data for a live demo."""

import argparse
from datetime import date, timedelta
import os
from pathlib import Path
import sys

from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlmodel import Session, col, select

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from db.initdb import read_config
from models import schema as tables
from models.dbservice import DBService
from models.precincts.rules import database_now

DOMAIN = "example.com"
DEMO_PASSWORD = "password"
ADMIN_EMAIL = f"admin@{DOMAIN}"
OPEN_ELECTION = "Demo Iowa City Municipal Election"
MYSQL_UNKNOWN_DATABASE = 1049
ZIP_CODE = "52240"
DISTRICTS = ("North", "South", "West")

DEMO_ELECTIONS = (
    (
        OPEN_ELECTION,
        "Open",
        -1,
        14,
        "City Council At Large",
        ("Robin Ellis", "Sam Reed"),
        True,
    ),
    (
        "Demo Iowa City School Board Election",
        "Scheduled",
        16,
        17,
        "School Board",
        ("Jamie Brooks", "Drew Quinn"),
        True,
    ),
    (
        "Demo Iowa City Council Special Election",
        "Scheduled",
        21,
        22,
        "City Council District Seat",
        ("Jess Monroe", "Frankie Vale"),
        False,
    ),
    (
        "Demo Johnson County Supervisor Election",
        "Closed",
        -30,
        -29,
        "County Supervisor",
        ("Dana Lake", "Sky Rowan"),
        True,
    ),
)

DEMO_PROFILES = {
    "Robin Ellis": {
        "party_affiliation": "Independent",
        "biography": "A neighborhood association volunteer and local librarian.",
        "platform_summary": "Expand library hours and improve access to city services.",
    },
    "Sam Reed": {
        "party_affiliation": "Nonpartisan",
        "biography": "A small-business owner who serves on a local transportation committee.",
        "platform_summary": "Improve bus frequency and repair sidewalks near schools.",
    },
    "Jamie Brooks": {
        "party_affiliation": "Nonpartisan",
        "biography": "A former elementary school teacher and current reading tutor.",
        "platform_summary": "Expand literacy tutoring and support new teachers.",
    },
    "Drew Quinn": {
        "party_affiliation": "Nonpartisan",
        "biography": "A parent volunteer who helps coordinate after-school activities.",
        "platform_summary": "Improve school transportation and expand after-school programs.",
    },
    "Jess Monroe": {
        "party_affiliation": "Independent",
        "biography": "A housing counselor who works with first-time renters.",
        "platform_summary": "Increase affordable housing options and improve tenant services.",
    },
    "Frankie Vale": {
        "party_affiliation": "Nonpartisan",
        "biography": "A civil engineer who volunteers on neighborhood improvement projects.",
        "platform_summary": "Prioritize street maintenance and improve neighborhood drainage.",
    },
    "Dana Lake": {
        "party_affiliation": "Independent",
        "biography": "A former county outreach coordinator who works with rural communities.",
        "platform_summary": "Expand access to county health and emergency services.",
    },
    "Sky Rowan": {
        "party_affiliation": "Independent",
        "biography": "A local farmer and volunteer on a watershed advisory committee.",
        "platform_summary": "Improve rural roads and support water quality projects.",
    },
}


def _backfill_candidate_profiles(session: Session) -> None:
    for election_name, _, _, _, race_name, names, _ in DEMO_ELECTIONS:
        candidates = session.exec(
            select(tables.Candidate)
            .join(tables.Race)
            .join(tables.Election)
            .where(
                col(tables.Election.name) == election_name,
                col(tables.Race.name) == race_name,
                col(tables.Candidate.name).in_(names),
            )
            .with_for_update()
        ).all()
        for candidate in candidates:
            for field, value in DEMO_PROFILES[candidate.name].items():
                if not (getattr(candidate, field) or "").strip():
                    setattr(candidate, field, value)


def _account(
    session: Session,
    role_id: int,
    login: str,
    name: str,
    *,
    precinct_id: int | None = None,
    dob: date | None = None,
) -> int:
    account = tables.Account(
        role_id=role_id, precinct_id=precinct_id, account_status="Approved"
    )
    session.add(account)
    session.flush()
    assert account.user_id is not None
    session.add(
        tables.User(
            user_id=account.user_id,
            email=f"{login}@{DOMAIN}",
            name=name,
            carrier="Other",
            dob=dob,
            password_hash=tables.User.hash_for_storage(DEMO_PASSWORD),
        )
    )
    return account.user_id


def seed_demo() -> bool:
    """Insert the demo or fill missing profiles on an existing demo."""
    with DBService.transaction() as session:
        # Lock a seeded role first so simultaneous runs check the same marker.
        session.exec(
            select(tables.Role.role_id)
            .where(col(tables.Role.role_name) == "Administrator")
            .with_for_update()
        ).one()
        if (
            session.exec(
                select(tables.Election.election_id).where(
                    col(tables.Election.name) == OPEN_ELECTION
                )
            ).first()
            is not None
        ):
            _backfill_candidate_profiles(session)
            return False

        role_ids = dict(
            session.exec(select(tables.Role.role_name, tables.Role.role_id)).all()
        )
        now = database_now().replace(microsecond=0)
        tables.Account.bootstrap(
            ADMIN_EMAIL, tables.User.hash_for_storage(DEMO_PASSWORD), "Alex Demo"
        )
        admin_id = session.exec(
            select(tables.User.user_id).where(col(tables.User.email) == ADMIN_EMAIL)
        ).one()
        state = session.exec(
            select(tables.State).where(col(tables.State.state_code) == "IA")
        ).one_or_none()
        if state is None:
            state = tables.State(state_code="IA", state_name="Iowa")
            session.add(state)
            session.flush()
        county = session.exec(
            select(tables.County).where(
                col(tables.County.state_id) == state.state_id,
                col(tables.County.county_name) == "Johnson",
            )
        ).one_or_none()
        if county is None:
            county = tables.County(state_id=state.state_id, county_name="Johnson")
            session.add(county)
            session.flush()
        city = session.exec(
            select(tables.City).where(
                col(tables.City.county_id) == county.county_id,
                col(tables.City.city_name) == "Iowa City",
            )
        ).one_or_none()
        if city is None:
            city = tables.City(county_id=county.county_id, city_name="Iowa City")
            session.add(city)
            session.flush()
        constituency = tables.Constituency(
            city_id=city.city_id, constituency_name="Demo Iowa City Council District"
        )
        session.add(constituency)
        session.flush()

        precincts: list[tables.Precinct] = []
        for district_index, district in enumerate(DISTRICTS, start=1):
            precinct = tables.Precinct(
                city_id=city.city_id,
                constituency_id=constituency.constituency_id,
                precinct_name=f"Demo Iowa City {district}",
            )
            session.add(precinct)
            session.flush()
            precinct_id = precinct.precinct_id
            precincts.append(precinct)
            session.add_all(
                [
                    tables.PrecinctProfile(
                        precinct_id=precinct_id,
                        polling_location=f"Demo {district} Community Center",
                        office_name="Demo Johnson County Election Office",
                        office_phone="3195550100",
                        office_email=f"office@{DOMAIN}",
                        office_mailing_address="1 Demo Square",
                    ),
                    tables.PrecinctConstituency(
                        precinct_id=precinct_id,
                        constituency_id=constituency.constituency_id,
                        elected_body="City Council",
                    ),
                ]
            )
            session.add_all(
                tables.ZipCoverage(
                    precinct_id=precinct_id,
                    zip_code=ZIP_CODE,
                    zip_plus4=f"{district_index * 1000 + index:04d}",
                )
                for index in range(1, 7)
            )

        north_id = precincts[0].precinct_id
        manager_id = _account(
            session,
            role_ids["Poll Manager"],
            "manager",
            "Casey North",
            precinct_id=north_id,
        )
        voter_id = _account(
            session,
            role_ids["Voter"],
            "voter",
            "Avery North",
            precinct_id=north_id,
            dob=date(1987, 5, 1),
        )
        session.add(
            tables.Address(
                user_id=voter_id,
                city_id=city.city_id,
                street="101 North Demo Avenue",
                zip_code=ZIP_CODE,
                zip_plus4="1001",
                verified=True,
            )
        )

        for name, status, start, end, office, candidates, publish in DEMO_ELECTIONS:
            election = tables.Election(
                name=name,
                election_status=status,
                start_date=now + timedelta(days=start),
                end_date=now + timedelta(days=end),
                created_by=admin_id,
            )
            session.add(election)
            session.flush()
            election_id = election.election_id
            # Keep West editable while the municipal election is underway.
            participants = precincts[:2] if status == "Open" else precincts
            for precinct in participants:
                session.add(
                    tables.ElectionPrecinct(
                        election_id=election_id,
                        precinct_id=precinct.precinct_id,
                    )
                )
            race = tables.Race(
                election_id=election_id,
                name=office,
                office_name=office,
                term_length_years=4,
                unopposed=False,
            )
            session.add(race)
            session.flush()
            for order, candidate in enumerate(candidates):
                profile = DEMO_PROFILES[candidate]
                session.add(
                    tables.Candidate(
                        race_id=race.race_id,
                        name=candidate,
                        display_order=order,
                        party_affiliation=profile["party_affiliation"],
                        biography=profile["biography"],
                        platform_summary=profile["platform_summary"],
                    )
                )
            session.add_all(
                tables.RaceApplicability(
                    election_id=election_id,
                    precinct_id=precinct.precinct_id,
                    race_id=race.race_id,
                )
                for precinct in participants
            )
            session.add(
                tables.ManagerAssignment(
                    election_id=election_id,
                    precinct_id=north_id,
                    manager_account_id=manager_id,
                )
            )
            session.flush()
            if publish:
                session.add_all(
                    tables.Ballot(
                        election_id=election_id,
                        precinct_id=precinct.precinct_id,
                        activation_start=election.start_date,
                        activation_end=election.end_date,
                    )
                    for precinct in participants
                )
            if start < 0:
                session.add(
                    tables.ElectionEligibility(
                        election_id=election_id,
                        user_id=voter_id,
                        zip_at_start=ZIP_CODE,
                        precinct_id=north_id,
                    )
                )
                session.add(
                    tables.EligibilitySnapshot(
                        election_id=election_id,
                        taken_at=election.start_date,
                        voter_count=1,
                    )
                )
    return True


def main() -> int:
    """Seed the selected schema and print new login credentials."""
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
            "Demo data conflicts with existing records. "
            "Use a fresh demo schema. No rows were committed.\n",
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
            f"Demo data already exists in {schema}. Filled missing candidate profiles."
        )
        return 0

    print(f"Seeded {schema} with four elections and three precincts.")
    print(f"Administrator: {ADMIN_EMAIL} (existing password if already bootstrapped)")
    print(f"Poll manager:  manager@{DOMAIN}")
    print(f"Voter:         voter@{DOMAIN}")
    print(f"Shared demo password: {DEMO_PASSWORD}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
