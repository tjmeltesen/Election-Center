from html import escape
from http import HTTPStatus

from controllers.base.rendering import template
from controllers.base.response import Response
from sqlalchemy.exc import IntegrityError

from models.dbservice import DBService
from models.precincts import assign_voter
from models.users.account import Account
from models.users.address import Address
from models.users.role import Role
from models.users.user import User
from services.logger import get_logger
from services.internal.documentStorage import (
    UploadedDocument,
    remove_documents,
    stage_documents,
)
from services.external.messaging.components.base import Carrier
from services.security.submissionValidation import (
    normalize_email,
    normalize_name,
    normalize_phone,
    normalize_street,
    normalize_zip,
    valid_address,
    valid_dob,
    valid_email,
    valid_name,
    valid_password,
    valid_phone,
)

logger = get_logger(__name__)


def register_form(message: str = "", status: HTTPStatus = HTTPStatus.OK) -> Response:
    """Show the public registration page with the supported phone carriers."""
    option = template("account_creation/option.html")
    carrier_options = "".join(
        option.substitute(
            value=escape(name),
            label=escape(name.replace("_", " ").title()),
            selected="",
        )
        for name in sorted(Carrier.__members__)
    )
    page = template("register_form.html").substitute(
        carrier_options=carrier_options, message=escape(message)
    )
    return Response(
        status=status, body=page.encode("utf-8"), headers={"Cache-Control": "no-store"}
    )


def register(
    password: str = "",
    confirm_password: str = "",
    address: str = "",
    email: str = "",
    phone: str = "",
    name: str = "",
    carrier: str = "",
    dob: str = "",
    zip_code: str = "",
    zip_plus4: str = "",
    documents: list[UploadedDocument] | None = None,
    **kwargs: object,
) -> Response:
    try:
        created_account = try_create_user(
            password,
            confirm_password,
            address,
            email,
            phone,
            name,
            carrier,
            dob,
            zip_code,
            documents=documents,
            zip_plus4=zip_plus4,
        )
    except ValueError as error:
        logger.warning(
            "Registration rejected: status=400 reason=document_or_account_validation_failed",
            exc_info=True,
        )
        return register_form(str(error), HTTPStatus.BAD_REQUEST)
    if created_account is None:
        return register_form(
            "Check your account information. An account may already use this email or phone.",
            HTTPStatus.BAD_REQUEST,
        )
    return Response(
        status=HTTPStatus.SEE_OTHER,
        location="/login_form.html",
    )


def try_create_user(
    password: str,
    confirm_password: str,
    address: str,
    email: str,
    phone: str = "",
    name: str = "",
    carrier: str = "",
    dob: str = "",
    zip_code: str = "",
    documents: list[UploadedDocument] | None = None,
    zip_plus4: str = "",
    **kwargs: object,
) -> Account | None:
    normalized_email = normalize_email(email)
    normalized_name = normalize_name(name)
    normalized_phone = normalize_phone(phone)
    street = normalize_street(address)
    postal_code = normalize_zip(zip_code)
    extension = (zip_plus4 or "").strip() or None
    if extension is not None and (
        postal_code is None
        or not (extension.isascii() and extension.isdecimal())
        or len(extension) != 4
    ):
        logger.warning("Registration fields failed validation: fields=('zip_plus4',)")
        return None
    if not _valid_registration(
        password,
        confirm_password,
        street,
        normalized_email,
        normalized_phone,
        normalized_name,
        dob,
        postal_code,
    ):
        return None
    staged = stage_documents(documents or [])
    try:
        with DBService.transaction():
            role = Role.get_by_name("Voter")
            if role is None:
                raise RuntimeError("Voter role is not configured")
            account = Account.create(
                role_id=role.role_id, account_status="Pending", documents=staged
            )
            User.create(
                user_id=account.user_id,
                email=normalized_email,
                password_hash=User.hash_for_storage(password),
                name=normalized_name,
                phone=normalized_phone,
                carrier=carrier,
                dob=dob or None,
            )
            Address.create(
                user_id=account.user_id,
                street=street,
                zip_code=postal_code,
                zip_plus4=extension,
            )
            # UC01-FR06: assign the new Voter to the precinct covering the ZIP+4.
            if account.user_id is not None:
                assign_voter(account.user_id, actor_user_id=account.user_id)
    except IntegrityError as error:
        remove_documents(staged)
        # Only duplicate constraints represent an already registered email/phone.
        if getattr(error.orig, "args", (None,))[0] != 1062:
            raise
        logger.warning("Registration rejected: reason=duplicate_account_information")
        return None
    except Exception:
        remove_documents(staged)
        raise
    return account


def _valid_registration(
    password: str,
    confirm_password: str,
    address: str | None,
    email: str,
    phone: str | None,
    name: str,
    dob: str,
    zip_code: str | None,
) -> bool:
    checks = {
        "password": valid_password(password, confirm_password),
        "address": bool(address) and valid_address(address, zip_code),
        "email": valid_email(email),
        "name": valid_name(name),
        "phone": valid_phone(phone),
        "dob": valid_dob(dob or None),
    }
    invalid_fields = tuple(name for name, valid in checks.items() if not valid)
    if invalid_fields:
        logger.warning(
            "Registration fields failed validation: status=400 fields=%s",
            invalid_fields,
        )
    return not invalid_fields
