"""Per-user friend-request rate limiting (services/friend_request_limiter.py)."""

from unittest.mock import patch

import pytest

from app.services import friend_request_limiter as limiter


@pytest.fixture(autouse=True)
def fresh_state():
    limiter.reset()
    yield
    limiter.reset()


def at(seconds):
    return patch("app.services.friend_request_limiter.time.monotonic", return_value=seconds)


class TestAllowFriendRequest:
    def test_allows_up_to_the_hourly_limit_then_refuses(self):
        with at(1000.0):
            assert all(limiter.allow_friend_request(7) for _ in range(limiter.MAX_REQUESTS_PER_WINDOW))
            assert limiter.allow_friend_request(7) is False

    def test_limits_are_per_user(self):
        with at(1000.0):
            for _ in range(limiter.MAX_REQUESTS_PER_WINDOW):
                limiter.allow_friend_request(7)
            assert limiter.allow_friend_request(8) is True

    def test_attempts_expire_after_the_window(self):
        with at(1000.0):
            for _ in range(limiter.MAX_REQUESTS_PER_WINDOW):
                limiter.allow_friend_request(7)
        with at(1000.0 + limiter.WINDOW_SECONDS + 1):
            assert limiter.allow_friend_request(7) is True

    def test_refused_requests_are_not_recorded(self):
        with at(1000.0):
            for _ in range(limiter.MAX_REQUESTS_PER_WINDOW + 5):
                limiter.allow_friend_request(7)
            assert limiter.tracked_attempts(7) == limiter.MAX_REQUESTS_PER_WINDOW


class TestSelfPruning:
    def test_prunes_idle_users_on_the_request_path_at_most_hourly(self):
        """The limiter lives in the web process; the scheduled cleanup job runs
        in the trader, so the limiter must prune its own memory."""
        with at(1000.0):
            limiter.allow_friend_request(1)
        with at(1000.0 + limiter.WINDOW_SECONDS + 1):
            limiter.allow_friend_request(2)  # triggers the hourly prune
            assert limiter.tracked_users() == {2}

    def test_does_not_prune_more_than_once_per_interval(self):
        with at(1000.0):
            limiter.allow_friend_request(1)
        with at(1010.0):
            limiter.allow_friend_request(2)
        with at(1000.0 + limiter.WINDOW_SECONDS + 1):
            limiter.allow_friend_request(3)  # prunes user 1 only
            assert limiter.tracked_users() == {2, 3}
        with at(1010.0 + limiter.WINDOW_SECONDS + 60):
            limiter.allow_friend_request(4)  # user 2 is now idle, but no prune is due yet
            assert limiter.tracked_users() == {2, 3, 4}

    def test_prune_returns_the_number_of_idle_users_removed(self):
        with at(1000.0):
            limiter.allow_friend_request(1)
            limiter.allow_friend_request(2)
        with at(1000.0 + limiter.WINDOW_SECONDS + 1):
            assert limiter.prune() == 2
            assert limiter.tracked_users() == set()
