from datetime import datetime, timedelta, timezone
import json
from unittest import mock
import unittest

from controllers import login as login_controller
from controllers.base.response import Response
from models.users.account import Account
from models.users.role import Role
from models.users.user import User
from services.security import session as session_service

PASSWORD = "farigirafiscool"
HASH = User.hash_for_storage(PASSWORD)
MAX = login_controller.MAX_FAILED_ATTEMPTS
MINUTES = login_controller.LOCKOUT_MINUTES


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def page(response: Response) -> str:
    assert isinstance(response, Response)
    assert response.status == 200
    assert response.location is None
    return response.body.decode("utf-8")


def is_home(body: Response) -> bool:
    return json.loads(page(body))["screen"] == "home"


def is_incorrect(body: Response) -> bool:
    return "Incorrect username or password." in page(body)


def is_locked(body: Response) -> bool:
    return "locked" in page(body)


def make_user(**overrides) -> Account:
    fields = dict(
        name="ryan",
        password_hash=HASH,
        email="ryan@x.com",
        user_id=42,
        phone=None,
        carrier=None,
        failed_attempts=0,
        locked_until=None,
    )
    fields.update(overrides)
    account_fields = {
        key: fields.pop(key) for key in ("failed_attempts", "locked_until")
    }
    return Account(
        user_id=42,
        role_id=1,
        role=Role(role_id=1, role_name="Voter"),
        user=User(**fields),
        **account_fields,
    )


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.user = make_user()
        patches = {
            "get_by_email": mock.patch.object(
                User, "get_by_email", return_value=self.user.user
            ),
            "account": mock.patch.object(Account, "get_by_id", return_value=self.user),
            "record": mock.patch.object(
                Account, "record_failed_login", autospec=True, return_value=None
            ),
            "clear": mock.patch.object(Account, "clear_failed_logins", autospec=True),
            "set_password": mock.patch.object(User, "set_password", autospec=True),
            "session": mock.patch.object(
                session_service, "create_session", return_value="session-token"
            ),
        }
        self.mocks = {}
        for name, p in patches.items():
            self.mocks[name] = p.start()
            self.addCleanup(p.stop)

    def test_correct_password_after_failures_resets_count(self):
        self.user.failed_attempts = 2
        self.assertTrue(is_home(login_controller.login("ryan", PASSWORD)))
        self.mocks["clear"].assert_called_once_with(self.user)

    def test_wrong_password_counts_and_shows_incorrect(self):
        body = login_controller.login("ryan", "wrong")
        self.assertTrue(is_incorrect(body))
        self.mocks["record"].assert_called_once_with(self.user, MAX, MINUTES)

    def test_wrong_password_that_triggers_lock_shows_lockout(self):
        self.mocks["record"].return_value = utc_now() + timedelta(minutes=MINUTES)
        self.assertTrue(is_locked(login_controller.login("ryan", "wrong")))

    def test_unknown_user_looks_like_wrong_password(self):
        self.mocks["get_by_email"].return_value = None
        with mock.patch.object(login_controller.hashing, "verify_password") as verify:
            body = login_controller.login("nobody", "whatever")
        self.assertTrue(is_incorrect(body))
        verify.assert_called_once_with("whatever", login_controller._DUMMY_HASH)
        self.mocks["record"].assert_not_called()

    def test_locked_account_refuses_even_correct_password(self):
        self.user.locked_until = utc_now() + timedelta(minutes=5)
        with mock.patch.object(User, "password_matches") as matches:
            body = login_controller.login("ryan", PASSWORD)
        self.assertTrue(is_locked(body))
        matches.assert_not_called()  # no guessing while locked
        self.mocks["record"].assert_not_called()

    def test_expired_lock_is_cleared_then_login_proceeds(self):
        self.user.failed_attempts = MAX
        self.user.locked_until = utc_now() - timedelta(minutes=1)

        def clear(user):
            user.failed_attempts, user.locked_until = 0, None

        self.mocks["clear"].side_effect = clear

        self.assertTrue(is_home(login_controller.login("ryan", PASSWORD)))
        self.mocks["clear"].assert_called_once_with(self.user)

    def test_outdated_hash_is_upgraded_on_login(self):
        with mock.patch.object(login_controller.hashing, "SCRYPT_N", 2**10):
            self.user.user.password_hash = User.hash_for_storage(PASSWORD)
        self.assertTrue(is_home(login_controller.login("ryan", PASSWORD)))
        self.mocks["set_password"].assert_called_once_with(self.user.user, PASSWORD)

    def test_current_hash_is_not_rewritten(self):
        login_controller.login("ryan", PASSWORD)
        self.mocks["set_password"].assert_not_called()

    def test_inactive_account_cannot_create_session(self):
        for status in ("Pending", "Denied", "Suspended"):
            with self.subTest(status=status):
                self.user.account_status = status
                self.assertFalse(
                    is_home(login_controller.login(self.user.user.email, PASSWORD))
                )
        self.mocks["session"].assert_not_called()

    def test_session_failure_does_not_show_success(self):
        self.mocks["session"].side_effect = RuntimeError("Database unavailable")
        with self.assertRaises(RuntimeError):
            login_controller.login(self.user.user.email, PASSWORD)

    def test_username_is_preserved_as_json_data(self):
        self.mocks["get_by_email"].return_value = None
        username = '<script>"x"</script>'
        body = json.loads(page(login_controller.login(username, "pw")))
        self.assertEqual(body["data"]["email"], username)

    def test_login_form_has_no_leftover_placeholders(self):
        body = page(login_controller.login_form_view())
        self.assertNotIn("$message", body)
        self.assertNotIn("$username", body)
        self.assertEqual(json.loads(body)["screen"], "sign-in")


if __name__ == "__main__":
    unittest.main()
