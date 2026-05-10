"""Device fingerprint hash is deterministic + sensitive to input changes."""

from __future__ import annotations

from middleware.device_fingerprint import compute_fingerprint_hash


def test_deterministic_for_same_inputs() -> None:
    a = compute_fingerprint_hash("UA-1", "1024x768", "America/Los_Angeles", "en-US")
    b = compute_fingerprint_hash("UA-1", "1024x768", "America/Los_Angeles", "en-US")
    assert a == b
    assert len(a) == 64


def test_different_inputs_change_hash() -> None:
    base = compute_fingerprint_hash("UA-1", "1024x768", "America/Los_Angeles", "en-US")
    assert compute_fingerprint_hash("UA-2", "1024x768", "America/Los_Angeles", "en-US") != base
    assert compute_fingerprint_hash("UA-1", "1280x720", "America/Los_Angeles", "en-US") != base
    assert compute_fingerprint_hash("UA-1", "1024x768", "America/New_York", "en-US") != base
    assert compute_fingerprint_hash("UA-1", "1024x768", "America/Los_Angeles", "fr-FR") != base


def test_no_collision_on_separator_swap() -> None:
    """A user agent of "A||B" must not collide with screen "A" + tz "B"."""
    h1 = compute_fingerprint_hash("A||B", "x", "y", "z")
    h2 = compute_fingerprint_hash("A", "B||x", "y", "z")
    assert h1 != h2
