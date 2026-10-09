import hashlib
import hmac
import secrets
import datetime
from datetime import timezone
from typing import Any
from dataclasses import dataclass
# scrypt cost settings. Change them here and nowhere else. 
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1

_SALT_BYTES = 16
_TOKEN_BYTES = 32

_MINUTES_TO_EXPIRE = 10 # One Time Code expires after 10 minutes

def hash_password(password: str, salt=None) -> tuple[Any | bytes, bytes]:
    salt = salt or secrets.token_bytes(_SALT_BYTES)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    return salt, digest


def verify_password(input_password: str, user_salt: bytes, user_hash: bytes) -> bool:
    _, digest = hash_password(input_password, user_salt)
    return hmac.compare_digest(digest, user_hash)

def generate_token() -> tuple[str, str]:
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    return token, hash_token(token)

def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_one_time_code() -> tuple[str, str, datetime]:
    code = "".join(secrets.choice("0123456789") for _ in range(6))
    expires_at = datetime.datetime.now(timezone.utc) + datetime.timedelta(minutes=_MINUTES_TO_EXPIRE)
    return code, hash_token(code), expires_at