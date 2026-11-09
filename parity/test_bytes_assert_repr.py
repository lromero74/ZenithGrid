"""A mismatched golden fixture must fail fast with a short report, not hang in pytest's difflib."""
import time

from conftest import bytes_mismatch_summary


def test_reports_offset_and_lengths():
    out = bytes_mismatch_summary(b"abcdef", b"abcXef")
    assert "6 vs 6 bytes" in out[0] and "offset 3" in out[0]


def test_length_only_difference_points_at_the_end():
    assert "offset 3" in bytes_mismatch_summary(b"abc", b"abcd")[0]


def test_large_mismatch_is_instant():
    left = b"\n".join(b"line %d" % i for i in range(200_000))
    right = left.replace(b"line 99999", b"line 99998")
    started = time.monotonic()
    bytes_mismatch_summary(left, right)
    assert time.monotonic() - started < 2
