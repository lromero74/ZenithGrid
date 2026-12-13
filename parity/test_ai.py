"""Parity: AI batch (credentials CRUD + status, providers, cost summary).

All 8 routes are ported to backend-rs. The Fernet scheme is shared with
backend/app/encryption.py (same algorithm, same ENCRYPTION_KEY source),
so seed rows mix Python-encrypted, legacy plaintext, and inactive
credentials. Credential seeds are inserted out of provider order so the
explicit ORDER BY on both sides is load-bearing; cost seeds mix provider
slug collisions ('openai' vs 'gpt', case), legacy NULL/empty model_used,
out-of-window rows, and other-user rows.
"""

from __future__ import annotations

import pytest

import seed

LIST = "GET /api/ai-credentials"
CREATE = "POST /api/ai-credentials"
STATUS = "GET /api/ai-credentials/status"
GET_ONE = "GET /api/ai-credentials/{provider}"
PUT_ONE = "PUT /api/ai-credentials/{provider}"
DEL_ONE = "DELETE /api/ai-credentials/{provider}"
PROVIDERS = "GET /api/ai-providers"
COST = "GET /api/ai/cost-summary"

CREDS_TABLES = ("content.ai_provider_credentials",)
# api_key ciphertext carries a random Fernet IV, so it can never match
# across sides; created/updated stamps are request-time on writes.
CREDS_VOLATILE = (
    "content.ai_provider_credentials.api_key",
    "content.ai_provider_credentials.created_at",
    "content.ai_provider_credentials.updated_at",
)
CREDS_TS = ["created_at", "updated_at"]

USER_TOK = seed.token(seed.USER_ID)
OTHER_TOK = seed.token(seed.OTHER_ID)
ADMIN_TOK = seed.token(seed.ADMIN_ID)

# Token produced by the Rust fernet crate (backend-rs fernet 0.2.2) with the
# parity ENCRYPTION_KEY; decrypts to 'rust-interop-probe-key-4417'.
# Regenerate: cargo test ai::tests::print_interop_token -- --nocapture
RUST_MADE_TOKEN = (
    "gAAAAABqvKy7JG9ouIOM50h8T9XGK4dDkF9ed4d6TYIat2d5nRPyV5xEDf9C0EYeFzw7d2nL6vfaUw7"
    "-Nz8BitKcH_ODA8cpubFA-xWtLi1XiDf-2Db_THw="
)


@pytest.fixture(scope="module", autouse=True)
def seed_ai(database):
    import pgcluster
    from app.encryption import encrypt_value

    enc = {
        "user_openai": encrypt_value("sk-openai-USER2-abcdefgh"),
        "user_muse": encrypt_value("sk-muse-USER2-xyzt1234"),
        "user_groq": encrypt_value("sk-groq-USER2-56781234"),
        "other_openai": encrypt_value("sk-openai-OTHER-9999key"),
        "admin_claude": encrypt_value("sk-claude-ADMIN-0000key"),
    }
    pgcluster.psql(
        f"""
        INSERT INTO content.ai_provider_credentials
          (id,user_id,provider,api_key,is_active,created_at,updated_at,last_used_at) VALUES
        (9001,2,'openai','{enc["user_openai"]}',true,
         '2026-09-01 10:00:01','2026-09-01 10:00:01','2026-09-05 10:00:00'),
        (9002,2,'muse','{enc["user_muse"]}',false,
         '2026-09-01 10:00:02','2026-09-01 10:00:02',NULL),
        (9003,2,'groq','{enc["user_groq"]}',true,
         '2026-09-01 10:00:03','2026-09-01 10:00:03',NULL),
        (9005,2,'gemini','GEMINI-PLAIN-LEGACY',true,
         '2026-09-01 10:00:05','2026-09-01 10:00:05',NULL),
        (9004,4,'openai','{enc["other_openai"]}',true,
         '2026-09-01 10:00:04','2026-09-01 10:00:04',NULL),
        (9006,1,'claude','{enc["admin_claude"]}',true,
         '2026-09-01 10:00:06','2026-09-01 10:00:06',NULL);
        SELECT setval('content.ai_provider_credentials_id_seq', 9100);
        INSERT INTO trading.ai_opinion_log
          (id,user_id,account_id,product_id,is_sell_check,signal,confidence,
           ai_model,model_used,input_tokens,output_tokens,cost_usd,created_at) VALUES
        (9001,2,NULL,'BTC-USD',false,'buy',70,'gpt','gpt-4o',100,50,0.0025,now()-interval '1 day'),
        (9002,2,NULL,'BTC-USD',false,'buy',80,'claude','claude-sonnet',200,80,0.005,now()-interval '2 days'),
        (9003,2,NULL,'BTC-USD',false,'sell',60,'openai','gpt-4o',300,100,0.0075,now()-interval '1 day'),
        (9004,2,NULL,'ETH-USD',false,'buy',75,'GPT','gpt-4o-mini',50,25,0.001,now()-interval '1 day'),
        (9005,2,NULL,'BTC-USD',false,'buy',70,'gemini',NULL,10,5,0.0005,now()-interval '3 days'),
        (9006,2,NULL,'BTC-USD',false,'buy',70,'gemini','',5,5,0.0002,now()-interval '1 day'),
        (9007,2,NULL,'BTC-USD',false,'buy',70,'gpt','gpt-4o',1000,500,0.05,now()-interval '30 days'),
        (9008,4,NULL,'BTC-USD',false,'buy',70,'gpt','gpt-4o',999,999,9.99,now()-interval '1 day'),
        (9009,2,NULL,'BTC-USD',false,'buy',70,NULL,NULL,7,3,0.0001,now()-interval '1 day'),
        (9010,2,NULL,'BTC-USD',false,'buy',70,'grok','grok-beta',60,30,0.0009,now()-interval '12 hours');
        SELECT setval('trading.ai_opinion_log_id_seq', 9200);
        """,
        db="zenith_parity_seed",
    )
    yield
    pgcluster.psql(
        "DELETE FROM content.ai_provider_credentials WHERE id BETWEEN 9001 AND 9006;"
        "SELECT setval('content.ai_provider_credentials_id_seq', 100);"
        "DELETE FROM trading.ai_opinion_log WHERE id BETWEEN 9001 AND 9010;"
        "SELECT setval('trading.ai_opinion_log_id_seq', 1);",
        db="zenith_parity_seed",
    )


def get(pair, path, token=USER_TOK, **kw):
    return pair.call("GET", path, token=token, **kw)


# ---------------------------------------------------------------------------
# GET /api/ai-credentials
# ---------------------------------------------------------------------------


@pytest.mark.covers(LIST)
def test_list_happy(pair):
    get(pair, "/api/ai-credentials").assert_same()


@pytest.mark.covers(LIST)
def test_list_other_user_sees_only_own(pair):
    get(pair, "/api/ai-credentials", token=OTHER_TOK).assert_same()


@pytest.mark.covers(LIST)
def test_list_admin(pair):
    get(pair, "/api/ai-credentials", token=ADMIN_TOK).assert_same()


@pytest.mark.covers(LIST)
def test_list_requires_auth(pair):
    pair.call("GET", "/api/ai-credentials").assert_same()


# ---------------------------------------------------------------------------
# POST /api/ai-credentials
# ---------------------------------------------------------------------------


@pytest.mark.covers(CREATE)
def test_post_create(pair):
    pair.call("POST", "/api/ai-credentials", token=ADMIN_TOK,
              json_body={"provider": "groq", "api_key": "sk-groq-fresh-12345678"},
              tables=CREDS_TABLES, ignore=CREDS_TS,
              ignore_columns=CREDS_VOLATILE).assert_same()


@pytest.mark.covers(CREATE)
def test_post_upsert_existing_reactivates(pair):
    pair.call("POST", "/api/ai-credentials", token=ADMIN_TOK,
              json_body={"provider": "claude", "api_key": "sk-claude-rotated-9999"},
              tables=CREDS_TABLES, ignore=CREDS_TS,
              ignore_columns=CREDS_VOLATILE).assert_same()


@pytest.mark.covers(CREATE)
def test_post_provider_case_insensitive(pair):
    pair.call("POST", "/api/ai-credentials", token=ADMIN_TOK,
              json_body={"provider": "OPENAI", "api_key": "sk-openai-upper-1234"},
              tables=CREDS_TABLES, ignore=CREDS_TS,
              ignore_columns=CREDS_VOLATILE).assert_same()


@pytest.mark.covers(CREATE)
def test_post_invalid_provider(pair):
    pair.call("POST", "/api/ai-credentials", token=ADMIN_TOK,
              json_body={"provider": "nope", "api_key": "x"},
              tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(CREATE)
def test_post_missing_api_key(pair):
    pair.call("POST", "/api/ai-credentials", token=ADMIN_TOK,
              json_body={"provider": "groq"}, tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(CREATE)
def test_post_missing_provider(pair):
    pair.call("POST", "/api/ai-credentials", token=ADMIN_TOK,
              json_body={"api_key": "x"}, tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(CREATE)
def test_post_null_body(pair):
    pair.call("POST", "/api/ai-credentials", token=ADMIN_TOK,
              json_body=None, tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(CREATE)
def test_post_forbidden(pair):
    pair.call("POST", "/api/ai-credentials", token=USER_TOK,
              json_body={"provider": "groq", "api_key": "x"},
              tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(CREATE)
def test_post_requires_auth(pair):
    pair.call("POST", "/api/ai-credentials",
              json_body={"provider": "groq", "api_key": "x"}).assert_same()


# ---------------------------------------------------------------------------
# GET /api/ai-credentials/status
# ---------------------------------------------------------------------------


@pytest.mark.covers(STATUS)
def test_status_user(pair):
    get(pair, "/api/ai-credentials/status").assert_same()


@pytest.mark.covers(STATUS)
def test_status_other(pair):
    get(pair, "/api/ai-credentials/status", token=OTHER_TOK).assert_same()


@pytest.mark.covers(STATUS)
def test_status_admin(pair):
    get(pair, "/api/ai-credentials/status", token=ADMIN_TOK).assert_same()


@pytest.mark.covers(STATUS)
def test_status_reads_persisted_provider_drift(pair, monkeypatch):
    import pgcluster

    reset = pair.reset

    def reset_with_drift_status():
        reset()
        pgcluster.psql(
            """
            INSERT INTO system.settings (key, value, value_type) VALUES (
                'ai_drift_status',
                '{"version":1,"providers":{
                    "groq":{"status":"degraded","reason":"Model unavailable","model_live":false,
                            "last_error_class":"model_not_found","since":"2026-09-05T10:00:00.42",
                            "checked_at":"2026-09-05T12:00:00+00:00","model_ids":["test-model"]},
                    "muse":{"status":"unknown","checked_at":"invalid"}
                }}',
                'string'
            )
            """,
            pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_drift_status)
    user = get(pair, "/api/ai-credentials/status").assert_same()
    other = get(pair, "/api/ai-credentials/status", token=OTHER_TOK).assert_same()
    user_status = {row["provider"]: row for row in user.rs.json}
    other_status = {row["provider"]: row for row in other.rs.json}
    groq = user_status["groq"]
    assert groq["has_user_key"] is True
    assert other_status["groq"]["has_user_key"] is False
    assert groq["drift_status"] == other_status["groq"]["drift_status"] == "degraded"
    assert groq["drift_reason"] == "Model unavailable"
    assert groq["drift_model_live"] is False
    assert groq["drift_error_class"] == "model_not_found"
    assert groq["drift_since"] == "2026-09-05T10:00:00.420000"
    assert groq["drift_checked_at"] == "2026-09-05T12:00:00Z"
    assert "model_ids" not in groq
    assert user_status["muse"]["drift_checked_at"] is None
    assert user_status["grok"]["drift_status"] is None


@pytest.mark.covers(STATUS)
def test_status_requires_auth(pair):
    pair.call("GET", "/api/ai-credentials/status").assert_same()


# ---------------------------------------------------------------------------
# GET /api/ai-credentials/{provider}
# ---------------------------------------------------------------------------


@pytest.mark.covers(GET_ONE)
def test_get_encrypted(pair):
    get(pair, "/api/ai-credentials/openai").assert_same()


@pytest.mark.covers(GET_ONE)
def test_get_legacy_plaintext(pair):
    get(pair, "/api/ai-credentials/gemini").assert_same()


@pytest.mark.covers(GET_ONE)
def test_get_inactive_still_returned(pair):
    get(pair, "/api/ai-credentials/muse").assert_same()


@pytest.mark.covers(GET_ONE)
def test_get_case_insensitive(pair):
    get(pair, "/api/ai-credentials/OPENAI").assert_same()


@pytest.mark.covers(GET_ONE)
def test_get_invalid_provider(pair):
    get(pair, "/api/ai-credentials/nope").assert_same()


@pytest.mark.covers(GET_ONE)
def test_get_missing(pair):
    get(pair, "/api/ai-credentials/grok").assert_same()


@pytest.mark.covers(GET_ONE)
def test_get_other_users_row_invisible(pair):
    get(pair, "/api/ai-credentials/groq", token=OTHER_TOK).assert_same()


@pytest.mark.covers(GET_ONE)
def test_get_requires_auth(pair):
    pair.call("GET", "/api/ai-credentials/openai").assert_same()


# ---------------------------------------------------------------------------
# PUT /api/ai-credentials/{provider}
# ---------------------------------------------------------------------------


@pytest.mark.covers(PUT_ONE)
def test_put_rotate_key(pair):
    pair.call("PUT", "/api/ai-credentials/claude", token=ADMIN_TOK,
              json_body={"api_key": "sk-claude-put-rotate-1"},
              tables=CREDS_TABLES, ignore=CREDS_TS,
              ignore_columns=CREDS_VOLATILE).assert_same()


@pytest.mark.covers(PUT_ONE)
def test_put_toggle_active(pair):
    pair.call("PUT", "/api/ai-credentials/claude", token=ADMIN_TOK,
              json_body={"is_active": False},
              tables=CREDS_TABLES, ignore=CREDS_TS,
              ignore_columns=CREDS_VOLATILE).assert_same()


@pytest.mark.covers(PUT_ONE)
def test_put_empty_object(pair):
    pair.call("PUT", "/api/ai-credentials/claude", token=ADMIN_TOK,
              json_body={},
              tables=CREDS_TABLES, ignore=CREDS_TS,
              ignore_columns=CREDS_VOLATILE).assert_same()


@pytest.mark.covers(PUT_ONE)
def test_put_bad_key_type(pair):
    pair.call("PUT", "/api/ai-credentials/claude", token=ADMIN_TOK,
              json_body={"api_key": 123},
              tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(PUT_ONE)
def test_put_missing(pair):
    pair.call("PUT", "/api/ai-credentials/groq", token=ADMIN_TOK,
              json_body={"is_active": True},
              tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(PUT_ONE)
def test_put_invalid_provider(pair):
    pair.call("PUT", "/api/ai-credentials/nope", token=ADMIN_TOK,
              json_body={"is_active": True},
              tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(PUT_ONE)
def test_put_forbidden(pair):
    pair.call("PUT", "/api/ai-credentials/openai", token=USER_TOK,
              json_body={"is_active": True},
              tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(PUT_ONE)
def test_put_requires_auth(pair):
    pair.call("PUT", "/api/ai-credentials/openai",
              json_body={"is_active": True}).assert_same()


# ---------------------------------------------------------------------------
# DELETE /api/ai-credentials/{provider}
# ---------------------------------------------------------------------------


@pytest.mark.covers(DEL_ONE)
def test_delete_happy(pair):
    pair.call("DELETE", "/api/ai-credentials/claude", token=ADMIN_TOK,
              tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(DEL_ONE)
def test_delete_missing(pair):
    pair.call("DELETE", "/api/ai-credentials/groq", token=ADMIN_TOK,
              tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(DEL_ONE)
def test_delete_invalid_provider(pair):
    pair.call("DELETE", "/api/ai-credentials/nope", token=ADMIN_TOK,
              tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(DEL_ONE)
def test_delete_forbidden(pair):
    pair.call("DELETE", "/api/ai-credentials/openai", token=USER_TOK,
              tables=CREDS_TABLES).assert_same()


@pytest.mark.covers(DEL_ONE)
def test_delete_requires_auth(pair):
    pair.call("DELETE", "/api/ai-credentials/openai").assert_same()


# ---------------------------------------------------------------------------
# GET /api/ai-providers
# ---------------------------------------------------------------------------


@pytest.mark.covers(PROVIDERS)
def test_providers_happy(pair):
    get(pair, "/api/ai-providers").assert_same()


@pytest.mark.covers(PROVIDERS)
def test_providers_requires_auth(pair):
    pair.call("GET", "/api/ai-providers").assert_same()


# ---------------------------------------------------------------------------
# GET /api/ai/cost-summary
# ---------------------------------------------------------------------------


@pytest.mark.covers(COST)
def test_cost_default_window(pair):
    get(pair, "/api/ai/cost-summary").assert_same()


@pytest.mark.covers(COST)
def test_cost_wide_window(pair):
    get(pair, "/api/ai/cost-summary", params={"days": 30}).assert_same()


@pytest.mark.covers(COST)
def test_cost_narrow_window(pair):
    get(pair, "/api/ai/cost-summary", params={"days": 1}).assert_same()


@pytest.mark.covers(COST)
def test_cost_other_user(pair):
    get(pair, "/api/ai/cost-summary", token=OTHER_TOK).assert_same()


@pytest.mark.covers(COST)
def test_cost_no_rows(pair):
    get(pair, "/api/ai/cost-summary", token=ADMIN_TOK).assert_same()


@pytest.mark.covers(COST)
def test_cost_days_zero(pair):
    get(pair, "/api/ai/cost-summary", params={"days": 0}).assert_same()


@pytest.mark.covers(COST)
def test_cost_days_over_max(pair):
    get(pair, "/api/ai/cost-summary", params={"days": 366}).assert_same()


@pytest.mark.covers(COST)
def test_cost_days_not_an_int(pair):
    get(pair, "/api/ai/cost-summary", params={"days": "abc"}).assert_same()


@pytest.mark.covers(COST)
def test_cost_requires_auth(pair):
    pair.call("GET", "/api/ai/cost-summary").assert_same()


# ---------------------------------------------------------------------------
# Fernet interop (Python-encrypted rows are read above; here the reverse:
# a Rust-produced token must decrypt under backend/app/encryption.py).
# ---------------------------------------------------------------------------


def test_rust_token_decrypts_in_python():
    from app.encryption import decrypt_value, is_encrypted

    assert is_encrypted(RUST_MADE_TOKEN)
    assert decrypt_value(RUST_MADE_TOKEN) == "rust-interop-probe-key-4417"
