"""The redactor is security-critical: nothing secret-like may survive, normal data must."""

from __future__ import annotations

import base64
import json

import pytest

from zenithgrid_mcp.redaction import MAX_DEPTH, REDACTED, SECRET_KEY_FRAGMENTS, TOO_DEEP, is_secret_key, redact


def _b64url(value) -> str:
    raw = value.encode() if isinstance(value, str) else json.dumps(value).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


HEX64 = "9f2c7a1be34d5086a1c2d3e4f5a60718293a4b5c6d7e8f90a1b2c3d4e5f60718"
_PW = "hunter2" + "1234567890abcdef"  # fake, assembled at runtime so no literal secret-shaped text is committed
B64 = base64.b64encode(f"Aladdin:open sesame\r\n{'Pass' + 'word'}:{_PW}".encode()).decode()
JWT = ".".join(  # a JWT-shaped string built at runtime so the repo holds no literal token
    [
        _b64url({"alg": "HS256", "typ": "JWT"}),
        _b64url({"sub": "7", "exp": 1765700000}),
        _b64url("signature-part-here-123456"),
    ]
)
PEM = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----"


def _dump(value) -> str:
    return json.dumps(value)


# The fragments the task specification requires, listed here independently of the module under test so that
# silently dropping one from SECRET_KEY_FRAGMENTS is caught.
SPEC_FRAGMENTS = [
    "secret",
    "private_key",
    "privatekey",
    "api_key",
    "apikey",
    "token",
    "password",
    "passphrase",
    "mnemonic",
    "seed",
    "webhook",
    "authorization",
    "jwt",
    "session",
    "credential",
    "signing",
]
EXTRA_FRAGMENTS = [
    "rpc_url",
    "rpcurl",
    "cookie",
    "bearer",
    "totp",
    "passwd",
    "verification_code",
    "backup_code",
    "recovery_code",
]


class TestKeyMatching:
    def test_module_set_contains_every_required_fragment(self):
        assert set(SPEC_FRAGMENTS + EXTRA_FRAGMENTS) <= SECRET_KEY_FRAGMENTS

    @pytest.mark.parametrize("fragment", SPEC_FRAGMENTS + EXTRA_FRAGMENTS)
    def test_every_fragment_is_detected_in_any_case_and_style(self, fragment):
        # Each fragment must trigger on its own, with prefixes/suffixes, any case, any separator.
        for key in (fragment, fragment.upper(), f"my_{fragment}_value", f"x-{fragment.replace('_', '-')}-y"):
            assert is_secret_key(key), key
        # And a payload keyed that way must be masked end to end, at depth.
        out = redact({"outer": [{f"x_{fragment}_y": HEX64}]})
        assert HEX64 not in _dump(out)

    @pytest.mark.parametrize(
        "key",
        [
            "secret",
            "client_secret",
            "private_key",
            "privateKey",
            "api_key",
            "apiKey",
            "API_KEY",
            "api_key_name",
            "api_private_key",
            "access_token",
            "refresh_token",
            "device_trust_token",
            "password",
            "hashed_password",
            "passphrase",
            "mnemonic",
            "seed_phrase",
            "webhook_url",
            "Authorization",
            "jwt",
            "session_id",
            "credentials",
            "signing_key",
            "rpc_url",
            "totp_secret",
            "Set-Cookie",
            "bearer",
            "wallet_private_key",
        ],
    )
    def test_spec_and_extra_names_are_secret(self, key):
        assert is_secret_key(key)

    @pytest.mark.parametrize(
        "key",
        ["name", "balance", "product_id", "profit_btc", "wallet_address", "status", "created_at", "bot_id", "notes"],
    )
    def test_ordinary_names_are_not_secret(self, key):
        assert not is_secret_key(key)

    def test_non_string_keys_do_not_crash(self):
        assert redact({1: "a", None: "b"}) == {"1": "a", "None": "b"}


class TestRedactDicts:
    def test_secret_key_values_are_masked_not_returned(self):
        out = redact({"api_secret": HEX64, "name": "Main"})
        assert out == {"api_secret": REDACTED, "name": "Main"}

    def test_value_of_any_type_under_secret_key_is_masked(self):
        payload = {"token": {"inner": HEX64}, "password": ["a", "b"], "secret": 12345678, "seed": B64}
        out = redact(payload)
        assert all(v == REDACTED for v in out.values())
        assert HEX64 not in _dump(out) and B64 not in _dump(out)

    def test_booleans_and_null_under_secret_keys_are_kept_because_they_cannot_hold_a_secret(self):
        out = redact({"has_api_key": True, "totp_secret": None, "token_required": False})
        assert out == {"has_api_key": True, "totp_secret": None, "token_required": False}

    def test_nested_dicts_and_lists_are_scrubbed_at_any_depth(self):
        payload = {
            "accounts": [
                {
                    "id": 1,
                    "name": "Coinbase main",
                    "api_key_name": "organizations/abc/apiKeys/def",
                    "api_private_key": PEM,
                    "settings": {"notify": {"telegram": {"bot_token": "123456:ABC-DEF", "chat_id": 99}}},
                },
                {"id": 2, "name": "DEX", "rpc_url": "https://eth-mainnet.example.test/v2/" + HEX64[:32], "chain_id": 1},
            ],
            "meta": [[{"session_id": "s-1"}], [{"jwt": JWT}]],
        }
        out = redact(payload)
        dumped = _dump(out)
        for needle in ("organizations/abc", "BEGIN PRIVATE KEY", "123456:ABC-DEF", HEX64[:32], JWT, "s-1"):
            assert needle not in dumped, needle
        # Ordinary neighbours survive.
        assert out["accounts"][0]["id"] == 1 and out["accounts"][0]["name"] == "Coinbase main"
        assert out["accounts"][0]["settings"]["notify"]["telegram"]["chat_id"] == 99
        assert out["accounts"][1]["chain_id"] == 1

    def test_does_not_mutate_the_input(self):
        payload = {"token": "abc", "items": [{"password": "x"}]}
        snapshot = json.loads(json.dumps(payload))
        redact(payload)
        assert payload == snapshot

    def test_key_value_pair_rows_with_secret_names_are_masked(self):
        rows = [
            {"key": "coinbase_api_secret", "value": "supersecretvalue"},
            {"name": "SIGNING_KEY", "value": "abcdef"},
            {"key": "min_profit_percentage", "value": "1.5"},
        ]
        out = redact(rows)
        assert out[0]["value"] == REDACTED
        assert out[1]["value"] == REDACTED
        assert out[2]["value"] == "1.5"


class TestRedactStrings:
    def test_jwt_under_a_harmless_key_is_masked(self):
        out = redact({"note": f"copied {JWT} from browser"})
        assert JWT not in _dump(out)

    def test_pem_block_under_a_harmless_key_is_masked(self):
        out = redact({"description": f"key follows {PEM} end"})
        assert "BEGIN PRIVATE KEY" not in _dump(out) and "MIIEvQIB" not in _dump(out)

    def test_bearer_header_text_is_masked(self):
        out = redact({"log": "sent Authorization: Bearer abc.def.ghi-123 to server"})
        assert "abc.def.ghi-123" not in _dump(out)

    def test_app_api_key_prefix_is_masked(self):
        out = redact({"message": "created key zgk_12_abcdefghijklmnopqrstuvwxyz012345"})
        assert "abcdefghijklmnopqrstuvwxyz012345" not in _dump(out)

    def test_url_credentials_and_url_key_segments_are_masked(self):
        out = redact(
            {
                "a": "https://user:hunter2@example.test/path",
                "b": "https://rpc.example.test/v2/" + HEX64[:32],
                "c": "https://api.example.test/data?apikey=abcd1234&symbol=BTC",
            }
        )
        dumped = _dump(out)
        assert "hunter2" not in dumped and HEX64[:32] not in dumped and "abcd1234" not in dumped
        assert "symbol=BTC" in dumped  # unrelated query params survive

    def test_normal_text_numbers_and_identifiers_are_untouched(self):
        payload = {
            "message": "Bought 0.0123 ETH-USD at 3,200.55 (DCA #2); take profit 1.5% reached",
            "product_id": "ETH-USD",
            "profit_btc": 0.00012345,
            "count": 42,
            "ratio": -3.5,
            "tx_hash": "0x" + HEX64,
            "wallet_address": "0x" + "ab" * 20,
            "url": "https://example.test/news/article-about-bitcoin",
            "flags": [True, False, None],
            "empty": {},
            "nothing": [],
        }
        assert redact(payload) == payload

    def test_non_json_types_are_passed_through_safely(self):
        assert redact(None) is None
        assert redact(3) == 3
        assert redact("plain") == "plain"
        assert redact((1, 2)) == [1, 2]

    def test_deeply_nested_structure_is_cut_off_instead_of_recursing_forever(self):
        node: dict = {"leaf": "ok"}
        for _ in range(MAX_DEPTH + 50):
            node = {"child": node}
        out = redact(node)
        dumped = _dump(out)
        assert TOO_DEEP in dumped
        assert "ok" not in dumped
