"""
This module is temporary until we have a proper validation system in place.
"""
import re

IDENTIFIER_PATTERN = re.compile(
    r"^(?:[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|[0-9]{10})$"
)

CODE_PATTERN = re.compile(
    r"^[0-9]{6}$"
)
def valid_identifier(identifier: str) -> bool:
    identifier = identifier.strip()
    if not identifier:
        return False
    if not IDENTIFIER_PATTERN.fullmatch(identifier):
        return False
    return True

def valid_code(code: str) -> bool:
    code = code.strip()
    if not code:
        return False
    if not CODE_PATTERN.fullmatch(code):
        return False
    return True