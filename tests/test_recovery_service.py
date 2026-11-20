"""Password recovery uses cookies, bounded code attempts, and model persistence."""

import unittest
from datetime import datetime
from unittest import mock

from controllers import recovery
from models.dbservice import DBService
from models.recoverydata import RecoveryDBConnector
from models.userdata import UserData
from models.accountdata import AccountData
from services.internal import recoveryService
from services.security import hashing

EMAIL, PHONE, CODE, TOKEN = (
    "voter@example.com",
    "3195550123",
    "123456",
    "random-recovery-token",
)
USER_ID = 42


class RecoveryBaseTestCase(unittest.TestCase):
    def setUp(self):
        for patcher in (
            mock.patch.object(recoveryService.GmailService, "send_email"),
            mock.patch.object(recoveryService.PhoneService, "send_sms"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)


class TestRecoveryService(RecoveryBaseTestCase):
    def test_send_recovery_email(self):
        with mock.patch.object(recoveryService.GmailService, "send_email") as send:
            recoveryService.send_recovery_email(EMAIL, CODE)
        self.assertEqual(send.call_args.args[0].to, EMAIL)
        self.assertIn(CODE, send.call_args.args[0].body)

    def test_send_recovery_sms(self):
        with mock.patch.object(recoveryService.PhoneService, "send_sms") as send:
            recoveryService.send_recovery_sms(PHONE, "Verizon", CODE)
        self.assertEqual(send.call_args.args[0].to, PHONE)
        self.assertIn(CODE, send.call_args.args[0].body)


class TestRecoveryController(RecoveryBaseTestCase):
    def test_start_email_and_phone_recovery_sets_cookie(self):
        user = AccountData(
            user_id=USER_ID,
            user_record=UserData(
                email=EMAIL,
                password_hash="",
                name="Voter",
                phone=PHONE,
                carrier="Verizon",
                user_id=USER_ID,
            ),
        )
        for identifier, lookup, delivery in (
            (EMAIL, "get_by_email", "send_recovery_email"),
            (PHONE, "get_by_phone", "send_recovery_sms"),
        ):
            with (
                self.subTest(identifier=identifier),
                mock.patch.object(AccountData, lookup, return_value=user),
                mock.patch.object(
                    RecoveryDBConnector, "create", return_value=TOKEN
                ) as create,
                mock.patch.object(recoveryService, delivery) as send,
            ):
                response = recovery.submit_recovery(identifier)
            self.assertEqual(response.location, "/code_confirmation.html")
            self.assertIn(
                f"recovery_token={TOKEN}; HttpOnly", response.headers["Set-Cookie"]
            )
            self.assertIn("Max-Age=600", response.headers["Set-Cookie"])
            self.assertEqual(create.call_args.args[0], USER_ID)
            self.assertEqual(send.call_args.args[0], identifier)

    def test_unknown_user_cannot_start_recovery(self):
        with mock.patch.object(AccountData, "get_by_email", return_value=None):
            response = recovery.submit_recovery(EMAIL)
        self.assertEqual(response.status, 400)
        self.assertIn(b"Unable to start recovery", response.body)

    def test_invalid_identifier_cannot_start_recovery(self):
        response = recovery.submit_recovery("not-an-email")
        self.assertEqual(response.status, 400)
        self.assertIn(b"Enter a valid email address", response.body)

    def test_invalid_confirmation_stays_on_code_form(self):
        with mock.patch.object(
            RecoveryDBConnector, "validate_recovery_code", side_effect=ValueError
        ):
            response = recovery.one_time_code_validation(CODE, None)
        self.assertEqual(response.status, 400)
        self.assertIn(b"Invalid or expired code", response.body)
        self.assertIn(b'action="/code-confirmation"', response.body)


class TestRecoveryDBConnector(RecoveryBaseTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(DBService, "transaction")
        self.transaction = patcher.start()
        self.addCleanup(patcher.stop)
        self.recovery_record = dict(
            reset_id=7,
            user_id=USER_ID,
            code_hash=hashing.hash_token(CODE),
            verified_at=None,
        )
        account = AccountData(
            user_id=USER_ID,
            user_record=UserData(EMAIL, "scrypt$test", user_id=USER_ID),
        )
        for patcher in (
            mock.patch.object(DBService, "credential_lock"),
            mock.patch.object(DBService, "get_row", return_value=self.recovery_record),
            mock.patch.object(AccountData, "get_by_id", return_value=account),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cursor = self.transaction.return_value.__enter__.return_value
        self.cursor.rowcount = 1

    def test_wrong_or_malformed_code_commits_attempt_before_raising(self):
        for code in ("999999", "bad"):
            with self.subTest(code=code):
                self.cursor.execute.reset_mock()
                with self.assertRaises(ValueError):
                    RecoveryDBConnector.validate_recovery_code(TOKEN, code)
                self.cursor.execute.assert_called_once()
                query, params = self.cursor.execute.call_args.args
                self.assertTrue(query.startswith("UPDATE password_reset"))
                self.assertEqual(params, (False, 1, 7, 5))
                self.assertEqual(
                    self.transaction.return_value.__exit__.call_args.args,
                    (None, None, None),
                )

    def test_valid_code_records_verification_without_incrementing_attempts(self):
        RecoveryDBConnector.validate_recovery_code(TOKEN, CODE)
        self.assertEqual(self.cursor.execute.call_args.args[1], (True, 0, 7, 5))
        self.assertEqual(
            self.transaction.return_value.__exit__.call_args.args,
            (None, None, None),
        )

    def test_missing_cookie_cannot_validate_or_reset(self):
        for action in (
            lambda: RecoveryDBConnector.validate_recovery_code(None, CODE),
            lambda: recoveryService.reset_password("password1", "password1", None),
        ):
            with self.assertRaises(ValueError):
                action()
        self.cursor.execute.assert_not_called()

    def test_revocation_failure_is_not_swallowed(self):
        self.recovery_record["verified_at"] = datetime.now()

        def execute(sql, params):
            if sql.startswith("UPDATE session"):
                raise RuntimeError("revocation failed")

        self.cursor.execute.side_effect = execute
        with self.assertRaises(RuntimeError):
            recoveryService.reset_password("password1", "password1", TOKEN)
        self.assertIs(
            self.transaction.return_value.__exit__.call_args.args[0], RuntimeError
        )

    def test_invalid_password_cannot_change_database(self):
        for password, confirm in (("short", "short"), ("password1", "password2")):
            with self.subTest(password=password), self.assertRaises(ValueError):
                recoveryService.reset_password(password, confirm, TOKEN)
        self.cursor.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
