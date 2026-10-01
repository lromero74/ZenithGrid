"""Byte-equivalence vectors for the Coinbase signing contract.

These fixed vectors are shared with the Rust client
(``backend-rs/src/exchange.rs``): both sides must produce byte-identical
HMAC signatures/headers for the same inputs. The JWT *claims* construction
is deterministic given a fixed ``now``; the ES256 signature bytes themselves
cannot be byte-identical across implementations (ECDSA uses a random nonce),
so both sides assert verification + claim shape instead.
"""

import jwt as pyjwt

from app.coinbase_api import auth

HMAC_VECTORS = [
    # (secret, timestamp, method, path, body, expected_hex)
    (
        "test-secret",
        "1700000000",
        "GET",
        "/api/v3/brokerage/transaction_summary",
        "",
        "8c88e875f4d9e5d0275fffe432bf33ad8f486742cca897c60394df23a0087810",
    ),
    (
        "s3cr3t-k3y",
        "1700000060",
        "POST",
        "/api/v3/brokerage/orders",
        '{"side":"BUY"}',
        "c153fc0056b73d152095615d5898845604cd43721d2c85707dad243562924c59",
    ),
    (
        "test-secret",
        "1700000000",
        "GET",
        "/api/v3/brokerage/accounts/abc-123",
        "",
        "8c54ec340ddc1e4d49767dda35ed03886771220017de0555b5a0b205642c6933",
    ),
]

# Test-only EC P-256 key (same PEM embedded in backend-rs/src/exchange.rs).
TEST_KEY_NAME = "test-key-name"
TEST_PRIVATE_PEM = """-----BEGIN PRIVATE KEY-----
MIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQgXW1ek6QOq0w2MbJn
kEdhNcIaq6mflmCJdmkoIvr4gkShRANCAAQX2yAlK3d9355dtYNOsSTE7Paf/eaG
Nov5NvGmRBl51Q35yINLDs8OXLKdPMew6z4iW/b56kerGh2+oqlnPdFm
-----END PRIVATE KEY-----"""
TEST_PUBLIC_PEM = """-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEF9sgJSt3fd+eXbWDTrEkxOz2n/3m
hjaL+TbxpkQZedUN+ciDSw7PDlyynTzHsOs+Ilv2+epHqxodvqKpZz3RZg==
-----END PUBLIC KEY-----"""


def test_hmac_vectors_byte_identical():
    for secret, ts, method, path, body, expected in HMAC_VECTORS:
        assert auth.generate_hmac_signature(secret, ts, method, path, body) == expected


def test_jwt_uri_strips_query_and_claims_shape():
    token = auth.generate_jwt(
        TEST_KEY_NAME, TEST_PRIVATE_PEM, "GET", "/api/v3/brokerage/transaction_summary?limit=10"
    )
    claims = pyjwt.decode(token, TEST_PUBLIC_PEM, algorithms=["ES256"], options={"verify_exp": False})
    assert claims["sub"] == TEST_KEY_NAME
    assert claims["iss"] == "cdp"
    assert claims["uri"] == "GET api.coinbase.com/api/v3/brokerage/transaction_summary"
    assert claims["exp"] - claims["nbf"] == 120
    header = pyjwt.get_unverified_header(token)
    assert header["alg"] == "ES256"
    assert header["kid"] == TEST_KEY_NAME
    assert "nonce" in header


def test_base_url_and_paths():
    assert auth.BASE_URL == "https://api.coinbase.com"


# Test-only SEC1 key pair (generated locally via
# `openssl ecparam -genkey -name prime256v1`, same key embedded in
# backend-rs/src/exchange.rs; never a live key). Coinbase CDP/Advanced Trade
# issues this PEM shape ("BEGIN EC PRIVATE KEY"), which the Rust client must
# also accept (SEC1 DER wrapped to PKCS#8 before ring from_pkcs8).
TEST_SEC1_PRIVATE_PEM = """-----BEGIN EC PRIVATE KEY-----
MHcCAQEEIOjGz/HeCTitBnSh0AYJ+YOcksnWHJQu4KBC/+AjLUdooAoGCCqGSM49
AwEHoUQDQgAEQIYGEtCYajhlpXm5NEOIfEYV5PgwfCmBxcIMPsouNOm7NNYBPSrZ
5l3dJR+RGJ7dB244yI4/dHbXYg1xF4xGTQ==
-----END EC PRIVATE KEY-----"""
TEST_SEC1_PUBLIC_PEM = """-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEQIYGEtCYajhlpXm5NEOIfEYV5Pgw
fCmBxcIMPsouNOm7NNYBPSrZ5l3dJR+RGJ7dB244yI4/dHbXYg1xF4xGTQ==
-----END PUBLIC KEY-----"""


def test_jwt_sec1_pem_verifies():
    token = auth.generate_jwt(
        TEST_KEY_NAME,
        TEST_SEC1_PRIVATE_PEM,
        "GET",
        "/api/v3/brokerage/transaction_summary",
    )
    claims = pyjwt.decode(
        token,
        TEST_SEC1_PUBLIC_PEM,
        algorithms=["ES256"],
        options={"verify_exp": False},
    )
    assert claims["sub"] == TEST_KEY_NAME
    assert claims["iss"] == "cdp"
    uri = "GET api.coinbase.com/api/v3/brokerage/transaction_summary"
    assert claims["uri"] == uri
    assert claims["exp"] - claims["nbf"] == 120
    header = pyjwt.get_unverified_header(token)
    assert header["alg"] == "ES256"
    assert header["kid"] == TEST_KEY_NAME
