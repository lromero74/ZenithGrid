"""Offline integrity checks for the third-party contract canaries.

The canary suite's value depends on properties that no live test can assert
about itself:

* every registered service still has a live test, and every live test is
  registered — so deleting or renaming one cannot silently shrink coverage;
* the whole file stays gated on the live switch, so adding a test can never
  make the offline suite reach the network;
* the probes import the application lazily (inside the test bodies), so
  importing the module offline is free.

Everything here runs offline and network-free.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CANARY_PATH = REPO_ROOT / "backend" / "tests" / "contract" / "test_third_party_contract.py"


def _load():
    spec = importlib.util.spec_from_file_location("_third_party_contract_integrity", CANARY_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def canary():
    return _load()


def _live_test_names(module) -> set:
    return {
        name for name, value in vars(module).items()
        if name.startswith("test_") and callable(value)
    }


def test_registry_and_live_tests_agree(canary):
    """No canary without a registry entry, no registry entry without a canary."""
    registered = {entry["test"] for entry in canary.CANARY_REGISTRY.values()}
    defined = _live_test_names(canary)

    assert defined, "the contract canary module defines no live tests"
    assert defined == registered, (
        f"canary suite and registry drifted: "
        f"unregistered tests={sorted(defined - registered)}, "
        f"registry entries with no test={sorted(registered - defined)}"
    )


def test_every_registry_entry_says_what_breaks(canary):
    """A canary that cannot say why it exists is not worth the network call."""
    for key, entry in canary.CANARY_REGISTRY.items():
        assert entry.get("service"), f"registry entry {key} has no service name"
        assert entry.get("why"), f"registry entry {key} does not say what breaks if it fails"


def test_every_live_test_is_gated_on_the_live_switch():
    """The offline suite must stay network-free: the gate is module-wide."""
    source = CANARY_PATH.read_text(encoding="utf-8")

    assert "pytest.mark.skipif(not LIVE" in source, (
        "the canary module no longer skips on the live switch — the offline "
        "suite would hit the network"
    )
    assert "CONTRACT_LIVE" in source


def test_third_party_dependencies_have_coverage(canary):
    """A new third-party dependency needs a canary, not a silent assumption."""
    required = {
        "coinbase": "Coinbase Advanced Trade prices, candles and book",
        "coingecko": "CoinGecko supply data for delist risk",
        "news": "the seeded RSS feeds the news surface reads",
        "ses": "AWS SES mail delivery",
        "alternative": "Alternative.me Fear & Greed (drives the fear/greed indicator)",
        "blockchain": "blockchain.info block height (news metrics surface)",
        "mempool": "mempool.space congestion/fees/hashrate (news metrics surface)",
        "treasury": "US Treasury debt data (news metrics surface)",
        "fred": "FRED GDP for the debt-to-GDP ratio (news metrics surface)",
        "coincap": "CoinCap icons (silently fall back to SVG when the contract moves)",
        "anthropic": "AI provider auth + model surface (drives get_ai_client)",
    }
    registered = " ".join(
        f"{entry['service']} {key}" for key, entry in canary.CANARY_REGISTRY.items()
    ).lower()

    for token, description in required.items():
        assert token in registered, (
            f"no contract canary covers {description!r}; add one to "
            f"CANARY_REGISTRY (or record why it cannot be covered)"
        )
