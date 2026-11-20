"""UserData only persists the user_record table."""

import unittest
from unittest import mock

from models.dbservice import DBService
from models.userdata import UserData


class UserDataTests(unittest.TestCase):
    def test_update_only_changes_user_record(self):
        user = UserData(
            email=" VOTER@EXAMPLE.COM ",
            password_hash="scrypt$test",
            name="Jane Doe",
            user_id=42,
            record_id=7,
        )
        with (
            mock.patch.object(
                DBService,
                "get_row",
                return_value={
                    "user_id": 42,
                    "record_id": 7,
                    "email": "voter@example.com",
                    "password_hash": "scrypt$test",
                },
            ) as get_row,
            mock.patch.object(DBService, "execute", return_value=1) as execute,
        ):
            user.update()
        self.assertEqual(user.email, "voter@example.com")
        self.assertEqual(user.record_id, 7)
        self.assertEqual(get_row.call_args.args[1], (42,))
        execute.assert_called_once()
        self.assertTrue(execute.call_args.args[0].startswith("UPDATE user_record SET"))
        self.assertEqual(execute.call_args.args[1][-1], 42)

    def test_lookup_returns_only_user_record_fields(self):
        with mock.patch.object(
            DBService,
            "get_row",
            return_value={
                "record_id": 7,
                "user_id": 42,
                "email": "voter@example.com",
                "password_hash": "scrypt$test",
                "name": "Jane Doe",
            },
        ) as get_row:
            user = UserData.get_by_email(" VOTER@EXAMPLE.COM ")
        self.assertEqual(user.record_id, 7)
        self.assertFalse(hasattr(user, "account_status"))
        self.assertNotIn("JOIN", get_row.call_args.args[0])
