from models.userdata import UserData
import hashlib
import os


def register(username: str, password: str, confirm_password: str, address: str, email: str, phone: str) -> bytes:
    result = try_create_user(username, password, confirm_password, address, email, phone)
    if result == None:
        return bytes("FAILURE!", "utf-8")
    else:
        return bytes("Success!", "utf-8")


def try_create_user(
        username: str,
        password: str,
        confirm_password: str,
        address: str,
        email: str,
        phone: str
) -> UserData | None:
    if (
        password != confirm_password
        or len(password) < 7
        or UserData.get_user(username) != None
        or address_is_valid(address) == False
    ):
        return None

    hash: str = UserData.hash_for_storage(password)
    result: UserData = UserData.create(username, hash, address, email, phone)
    return result

    
def hash_password(password: str) -> bytes:
    password_bytes = password.encode()
    salt = os.urandom(16)
    hash = hashlib.scrypt(password_bytes, salt=salt, n=2**8, r=8, p=1)
    return hash + salt


def address_is_valid(address: str) -> bool:
    return True # TODO implement