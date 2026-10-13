# class RootController:

from pathlib import Path

VIEWS_PAGES = (
    Path(__file__).resolve().parent.parent
    / "views"
)
def root_controller() -> bytes:
    return (VIEWS_PAGES / "test.html").read_bytes()

def register_controller() -> bytes:
    return (VIEWS_PAGES / "register_form.html").read_bytes()

def recovery_controller() -> bytes:
    return (VIEWS_PAGES / "recovery.html").read_bytes()

def code_controller() -> bytes:
    return (VIEWS_PAGES / "code_confirmation.html").read_bytes()

def new_password_controller() -> bytes:
    return (VIEWS_PAGES / "new_password.html").read_bytes()

def login_controller() -> bytes:
    return (VIEWS_PAGES / "login_form.html").read_bytes()


def confirmation_controller() -> bytes:
    return (VIEWS_PAGES / "confirmation.html").read_bytes()

