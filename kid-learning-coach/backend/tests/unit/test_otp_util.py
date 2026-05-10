"""OTP utilities: 6-digit numeric, deterministic hash, constant-time compare."""

from __future__ import annotations

from utils.otp import constant_time_equals, generate_otp, hash_otp


def test_generate_otp_is_six_digit_numeric() -> None:
    for _ in range(100):
        code = generate_otp()
        assert len(code) == 6
        assert code.isdigit()


def test_generate_otp_uniform_enough() -> None:
    seen = {generate_otp() for _ in range(50)}
    assert len(seen) > 1


def test_hash_otp_is_deterministic() -> None:
    assert hash_otp("123456") == hash_otp("123456")
    assert hash_otp("123456") != hash_otp("123457")


def test_hash_otp_is_64_hex() -> None:
    h = hash_otp("123456")
    assert len(h) == 64
    int(h, 16)


def test_constant_time_equals() -> None:
    assert constant_time_equals("abc", "abc")
    assert not constant_time_equals("abc", "abd")
    assert not constant_time_equals("abc", "ab")
