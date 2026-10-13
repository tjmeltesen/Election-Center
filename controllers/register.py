from models.userdata import UserData
import hashlib
import os
from controllers.base.response import Response


def register(username: str, password: str, confirm_password: str, address: str, email: str, phone: str) -> Response:
    result = try_create_user(username, password, confirm_password, address, email, phone)
    if result == None:
        return Response(status=400, body=bytes("FAILURE!", "utf-8"))
    else:
        return Response(status=200, body=bytes("Success!", "utf-8"))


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

    
def address_is_valid(address: str) -> bool:
    return True # TODO implement