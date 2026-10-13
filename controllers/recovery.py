from services.security.submissionValidation import valid_identifier, valid_code
from services.security.hashing import generate_one_time_code, hash_token
from services.internal import recoveryService
from models.recoverydata import RecoveryDBConnector
from controllers.base.response import Response
from datetime import datetime, timezone

_RETURN_TO_LOGIN_URL = "/login_form.html"
_RETURN_TO_CODE_CONFIRMATION_URL = "/code_confirmation.html"
_RETURN_TO_NEW_PASSWORD_URL = "/new_password.html"


def submit_recovery(identifier: str, carrier: str = "") -> Response:
    identifier = identifier.strip()
    if not valid_identifier(identifier):
        raise ValueError("Invalid identifier")
    if "@" not in identifier and not carrier:
        raise ValueError("Carrier is required for SMS recovery")

    code, code_hash, expires_at = generate_one_time_code()
    record = RecoveryDBConnector.create(
        identifier, code_hash, expires_at, 0, datetime.now(timezone.utc)
    )
    if not record:
        raise ValueError("Invalid recovery record")

    if "@" in identifier:
        recoveryService.send_recovery_email(identifier, code)
    else:
        recoveryService.send_recovery_sms(identifier, carrier, code)
    return Response(status=303, location=_RETURN_TO_CODE_CONFIRMATION_URL)


def one_time_code_validation(code: str) -> Response:
    code = code.strip()
    if not valid_code(code):
        raise ValueError("Invalid code")
    code_hash = hash_token(code)
    record = RecoveryDBConnector.get_by_code_hash(code_hash)
    if record is None or record.code_hash != code_hash:
        raise ValueError("Invalid code")
    if record.expires_at <= datetime.now(timezone.utc):
        raise ValueError("Code expired")
    return Response(status=303, location=_RETURN_TO_NEW_PASSWORD_URL)


def new_password_submission(
    new_password: str,
    confirmed_password: str,
    identifier: str = "",
    code: str = "",
) -> Response:
    if not RecoveryDBConnector.new_password_submission(
        new_password, confirmed_password, identifier, code
    ):
        raise ValueError("Account could not be updated")
    return Response(status=303, location=_RETURN_TO_LOGIN_URL) # TODO: Set Location to login page with status 303 on successful password update

