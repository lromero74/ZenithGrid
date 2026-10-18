"""Thin-book exit config validation (opt-in limit ladder)."""

import pytest

from app.exceptions import ValidationError
from app.services.bot_validation_service import (
    validate_strategy_config_bounds,
    validate_thin_book_exit_config,
)

OK = {"slippage_guard": True, "thin_book_exit_mode": "limit_ladder",
      "thin_book_ladder_steps": 3, "thin_book_ladder_step_pct": 0.5}


def test_absent_keys_and_default_mode_are_valid():
    validate_thin_book_exit_config({})
    validate_thin_book_exit_config(None)
    validate_thin_book_exit_config({"thin_book_exit_mode": "market_chunks"})


def test_ladder_mode_without_slippage_guard_is_valid_but_inert():
    # The guard is what triggers the ladder; a stale mode value must not block saving the bot.
    validate_thin_book_exit_config({**OK, "slippage_guard": False})


def test_valid_ladder_config_passes_and_bounds_hook_calls_it():
    validate_thin_book_exit_config(OK)
    validate_strategy_config_bounds("indicator_based", dict(OK))


@pytest.mark.parametrize("bad", [
    {"thin_book_exit_mode": "banana"},
    {"thin_book_ladder_steps": 1},
    {"thin_book_ladder_steps": 6},
    {"thin_book_ladder_steps": 2.5},
    {"thin_book_ladder_steps": True},
    {"thin_book_ladder_steps": "3"},
    {"thin_book_ladder_step_pct": 0},
    {"thin_book_ladder_step_pct": 5.5},
    {"thin_book_ladder_step_pct": float("nan")},
    {"thin_book_ladder_step_pct": "x"},
])
def test_bad_values_rejected(bad):
    with pytest.raises(ValidationError):
        validate_thin_book_exit_config({**OK, **bad})


def test_bad_values_rejected_through_bot_validator():
    with pytest.raises(ValidationError):
        validate_strategy_config_bounds("indicator_based", {**OK, "thin_book_ladder_steps": 9})
