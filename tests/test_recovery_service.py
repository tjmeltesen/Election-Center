import services.security.hashing as hashing
import time

def test_generate_recovery_token():
    code, code_hash, expires_at = hashing.generate_one_time_code()
    assert code is not None
    assert code_hash is not None
    assert expires_at is not None
    assert len(code) == 6
    assert len(code_hash) == 64

def test_two_time_codes_are_different():
    code1, code_hash1, expires_at1 = hashing.generate_one_time_code()
    time.sleep(1)
    code2, code_hash2, expires_at2 = hashing.generate_one_time_code()
    assert code1 != code2
    assert code_hash1 != code_hash2
    assert expires_at1 != expires_at2
