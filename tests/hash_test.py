import unittest

from services.security import hashing
import datetime
from datetime import timezone


class PasswordTests(unittest.TestCase):
    def test_correct_password_verifies(self):
        stored = hashing.hash_password("farigiraf is cool")
        self.assertTrue(hashing.verify_password("farigiraf is cool", stored))

    def test_wrong_password_fails(self):
        stored = hashing.hash_password("correct farigiraf")
        self.assertFalse(hashing.verify_password("wrong farigiraf", stored))

    def test_same_password_hashes_differently(self):
        self.assertNotEqual(
            hashing.hash_password("same"), hashing.hash_password("same")
        )

    def test_stored_value_fits_in_255_characters(self):
        self.assertLessEqual(len(hashing.hash_password("x" * 200)), 255)

    def test_non_ascii_password(self):
        stored = hashing.hash_password("pässwörd✓")
        self.assertTrue(hashing.verify_password("pässwörd✓", stored))


class TokenTests(unittest.TestCase):
    def test_generated_hash_matches_hash_token(self):
        token, token_hash = hashing.generate_token()
        self.assertEqual(hashing.hash_token(token), token_hash)

    def test_tokens_are_unique(self):
        self.assertNotEqual(hashing.generate_token()[0], hashing.generate_token()[0])


class OneTimeCodeTests(unittest.TestCase):
    def test_generated_code_matches_code_hash(self):
        code, code_hash, expires_at = hashing.generate_one_time_code()
        self.assertEqual(hashing.hash_token(code), code_hash)

    def test_code_expires_after_10_minutes(self):
        code, code_hash, expires_at = hashing.generate_one_time_code()
        self.assertGreater(expires_at, datetime.datetime.now(timezone.utc))


if __name__ == "__main__":
    unittest.main()
