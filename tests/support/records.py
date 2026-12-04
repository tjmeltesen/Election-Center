"""Build trusted fixture records without invoking the workflows under test."""

from datetime import date, datetime, timedelta, timezone

from sqlmodel import select, Session as DatabaseSession

from models.users.account import Account
from models.users.address import Address
from models.users.role import Role
from models.users.session import Session
from models.users.user import User
from services.security.hashing import hash_token


def account(
    session: DatabaseSession,
    *,
    name: str,
    email: str,
    password_hash: str,
    role: str = "Voter",
    status: str = "Approved",
    token: str | None = None,
    phone: str | None = None,
    carrier: str = "Other",
    dob: date | None = None,
    street: str | None = None,
    zip_code: str | None = None,
    city_id: int | None = None,
    precinct_id: int | None = None,
) -> Account:
    """Insert an account graph in the caller's fixture transaction.

    Optional personal/address/session data are explicit. No creation audits,
    notifications, or review requests are generated as a setup side effect.
    """
    role_record = session.exec(select(Role).where(Role.role_name == role)).one()
    record = Account(
        role_id=role_record.role_id, account_status=status, precinct_id=precinct_id
    )
    session.add(record)
    session.flush()
    session.add(
        User(
            user_id=record.user_id,
            email=email,
            name=name,
            password_hash=password_hash,
            phone=phone,
            carrier=carrier,
            dob=dob,
        )
    )
    if street is not None:
        session.add(
            Address(
                user_id=record.user_id,
                city_id=city_id,
                street=street,
                zip_code=zip_code,
            )
        )
    if token is not None:
        session.add(
            Session(
                user_id=record.user_id,
                session_token_hash=hash_token(token),
                expires_at=datetime.now(timezone.utc).replace(tzinfo=None)
                + timedelta(days=1),
            )
        )
    session.flush()
    return record
