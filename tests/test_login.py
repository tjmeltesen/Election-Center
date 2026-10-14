import os
import threading
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest import mock

from controllers import login as login_controller
from controllers.base.response import Response
from models.dbservice import DBService
from models.userdata import UserData

PASSWORD = "farigirafiscool"
HASH = UserData.hash_for_storage(PASSWORD)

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
    return "Welcome," in page(body)


def is_incorrect(body: Response) -> bool:
    return "Incorrect username or password." in page(body)


def is_locked(body: Response) -> bool:
    return "locked" in page(body)


def make_user(**overrides) -> UserData:
    fields = dict(username="ryan", password_hash=HASH, address=None, email="ryan@x.com",
                  phone=None, phone_carrier=None, failed_attempts=0, locked_until=None)
    fields.update(overrides)
    return UserData(**fields)


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.user = make_user()
        patches = {
            "get_user": mock.patch.object(UserData, "get_user", return_value=self.user),
            "record": mock.patch.object(UserData, "record_failed_login", autospec=True, return_value=None),
            "clear": mock.patch.object(UserData, "clear_failed_logins", autospec=True),
            "set_password": mock.patch.object(UserData, "set_password", autospec=True),
        }
        self.mocks = {}
        for name, p in patches.items():
            self.mocks[name] = p.start()
            self.addCleanup(p.stop)

    def test_correct_password_shows_homepage(self):
        body = login_controller.login("ryan", PASSWORD)
        self.assertTrue(is_home(body))
        self.mocks["record"].assert_not_called()
        self.mocks["clear"].assert_not_called()  # nothing to clear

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
        self.mocks["get_user"].return_value = None
        with mock.patch.object(login_controller.hashing, "verify_password") as verify:
            body = login_controller.login("nobody", "whatever")
        self.assertTrue(is_incorrect(body))
        verify.assert_called_once_with("whatever", login_controller._DUMMY_HASH)
        self.mocks["record"].assert_not_called()

    def test_locked_account_refuses_even_correct_password(self):
        self.user.locked_until = utc_now() + timedelta(minutes=5)
        with mock.patch.object(UserData, "password_matches") as matches:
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
            self.user.password_hash = UserData.hash_for_storage(PASSWORD)
        self.assertTrue(is_home(login_controller.login("ryan", PASSWORD)))
        self.mocks["set_password"].assert_called_once_with(self.user, PASSWORD)

    def test_current_hash_is_not_rewritten(self):
        login_controller.login("ryan", PASSWORD)
        self.mocks["set_password"].assert_not_called()

    def test_username_is_escaped_in_pages(self):
        self.mocks["get_user"].return_value = None
        body = page(login_controller.login('<script>"x"</script>', "pw"))
        self.assertNotIn("<script>", body)
        self.assertIn("&lt;script&gt;", body)

    def test_login_form_has_no_leftover_placeholders(self):
        body = page(login_controller.login_form_view())
        self.assertNotIn("$message", body)
        self.assertNotIn("$username", body)
        self.assertIn('action="/login"', body)


@unittest.skipUnless(os.getenv("RUN_DB_TESTS") == "1", "set RUN_DB_TESTS=1 to test against MySQL")
class LiveLoginTests(unittest.TestCase):
    def setUp(self):
        tag = uuid.uuid4().hex[:8]
        self.username = f"login_{tag}"
        self.assertIsNotNone(UserData.create(self.username, HASH, None, f"{tag}@test.example", None))
        self.addCleanup(lambda: UserData.get_user(self.username).remove())

    def stored(self) -> UserData:
        return UserData.get_user(self.username)

    def test_full_lockout_cycle(self):
        for attempt in range(1, MAX):
            with self.subTest(attempt=attempt):
                self.assertTrue(is_incorrect(login_controller.login(self.username, "wrong")))
        self.assertEqual(self.stored().failed_attempts, MAX - 1)

        self.assertTrue(is_locked(login_controller.login(self.username, "wrong")))
        self.assertIsNotNone(self.stored().locked_until)
        self.assertTrue(is_locked(login_controller.login(self.username, PASSWORD)))

        DBService.execute(  # pretend the lock ran out
            "UPDATE users SET locked_until = UTC_TIMESTAMP() - INTERVAL 1 MINUTE WHERE username = %s",
            (self.username,),
        )
        self.assertTrue(is_home(login_controller.login(self.username, PASSWORD)))
        after = self.stored()
        self.assertEqual((after.failed_attempts, after.locked_until), (0, None))

    def test_lock_lasts_the_configured_time(self):
        for _ in range(MAX):
            login_controller.login(self.username, "wrong")
        remaining = self.stored().locked_until - utc_now()
        self.assertTrue(timedelta(minutes=MINUTES - 1) < remaining <= timedelta(minutes=MINUTES))

    def test_success_resets_partial_count(self):
        login_controller.login(self.username, "wrong")
        login_controller.login(self.username, PASSWORD)
        self.assertEqual(self.stored().failed_attempts, 0)

    def test_simultaneous_wrong_guesses_are_all_counted(self):
        user = self.stored()
        threads = [
            threading.Thread(target=user.record_failed_login, args=(100, MINUTES))
            for _ in range(8)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.stored().failed_attempts, 8)

    def test_set_password_changes_only_the_password(self):
        before = self.stored()
        before.set_password("new password 1")
        after = self.stored()
        self.assertTrue(after.password_matches("new password 1"))
        self.assertFalse(after.password_matches(PASSWORD))
        self.assertEqual(after.email, before.email)


if __name__ == "__main__":
    unittest.main()