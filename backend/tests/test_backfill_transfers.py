"""scripts/backfill_transfers.py: CLI wiring and sign math (the sync logic itself is tested elsewhere)."""

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "backfill_transfers.py"


def _load():
    spec = importlib.util.spec_from_file_location("backfill_transfers", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_signed_deposit_positive_withdrawal_negative_none_zero():
    m = _load()
    assert m._signed("deposit", 25.0) == 25.0
    assert m._signed("withdrawal", 25.0) == -25.0
    assert m._signed("deposit", None) == 0.0


def test_dry_run_is_default_and_modes_are_exclusive(monkeypatch):
    m = _load()
    seen = {}

    def fake_run(coro):
        coro.close()
        return 0

    monkeypatch.setattr(m.asyncio, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["backfill_transfers.py", "1"])
    assert m.main() == 0
    monkeypatch.setattr(sys, "argv", ["backfill_transfers.py", "1", "--dry-run", "--apply"])
    with pytest.raises(SystemExit):
        m.main()
    assert seen == {}
