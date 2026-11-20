import hashlib
import hmac
import secrets
import datetime
from datetime import timezone
from services.logger import get_logger

logger = get_logger(__name__)

# scrypt cost settings. Change them here and nowhere else.
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1

_SALT_BYTES = 16
_TOKEN_BYTES = 32
_PREFIX = "scrypt"

_MINUTES_TO_EXPIRE = 10  # One Time Code expires after 10 minutes


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=256 * n * r
    )


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(_SALT_BYTES)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"{_PREFIX}${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    parsed = _parse(stored)
    if parsed is None:
        return False
    n, r, p, salt, expected = parsed
    try:
        actual = _scrypt(password, salt, n, r, p)
    except ValueError:
        logger.exception("Stored password hash could not be verified")
        return False
    return hmac.compare_digest(actual, expected)


def needs_rehash(stored: str) -> bool:
    parsed = _parse(stored)
    if parsed is None:
        return True
    n, r, p, _, _ = parsed
    return (n, r, p) != (SCRYPT_N, SCRYPT_R, SCRYPT_P)


def generate_token() -> tuple[str, str]:
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_csrf_token(session_token: str | None, path: str) -> str:
    """Bind a form token to its authenticated session and submission path."""
    if not session_token:
        return ""
    return hmac.new(
        session_token.encode(), f"s2-r03:{path}".encode(), hashlib.sha256
    ).hexdigest()


def validate_csrf_token(session_token: str | None, path: str, csrf_token: str) -> bool:
    expected = generate_csrf_token(session_token, path)
    valid = bool(
        expected
        and csrf_token
        and csrf_token.isascii()
        and hmac.compare_digest(expected, csrf_token)
    )
    if not valid:
        logger.warning("CSRF validation rejected: path=%s status=403", path)
    return valid


def generate_one_time_code() -> tuple[str, str, datetime.datetime]:
    code = "".join(secrets.choice("0123456789") for _ in range(6))
    expires_at = datetime.datetime.now(timezone.utc) + datetime.timedelta(
        minutes=_MINUTES_TO_EXPIRE
    )
    return code, hash_token(code), expires_at


def _parse(stored: str) -> tuple[int, int, int, bytes, bytes] | None:
    try:
        prefix, n, r, p, salt_hex, hash_hex = stored.split("$")
        if prefix != _PREFIX:
            logger.warning("Password hash rejected: reason=unsupported_hash_scheme")
            return None
        return int(n), int(r), int(p), bytes.fromhex(salt_hex), bytes.fromhex(hash_hex)
    except (AttributeError, ValueError):
        logger.warning("Password hash rejected: reason=malformed_hash_metadata")
        return None
