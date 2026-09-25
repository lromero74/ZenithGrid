"""The no-live-trading guards are active for the whole suite."""

import os
import socket

import pytest

import safety


def test_outbound_connections_are_blocked():
    with pytest.raises(OSError, match="parity safety"):
        socket.create_connection(("api.coinbase.com", 443), timeout=2)
    with pytest.raises(OSError, match="parity safety"):
        socket.create_connection(("104.18.0.1", 443), timeout=2)


def test_no_credentials_and_parity_database_only():
    safety.assert_safe_environment()
    assert "COINBASE_CDP_PRIVATE_KEY" not in os.environ


def test_seed_holds_no_exchange_keys(database):
    import pgcluster

    rows = pgcluster.psql(
        "SELECT count(*) FROM trading.accounts WHERE coalesce(api_key_name,'') <> '' "
        "OR coalesce(api_private_key,'') <> '' OR coalesce(wallet_private_key,'') <> ''",
        "zenith_parity_seed",
    )
    assert rows == "0"
