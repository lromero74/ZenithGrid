"""Tests for backend/app/trading_engine/order_submit.py shared primitives.

extract_order_id is the single authoritative order-id extraction every
submission path must use (success_response.order_id first, then top-level
order_id, else ""). Includes the parity check that realmoney_audit does
not carry its own divergent copy.
"""


from types import SimpleNamespace

from app.services import realmoney_audit as audit_mod
from app.trading_engine.order_submit import build_pending_order, extract_order_id


class TestExtractOrderId:
    """Unit tests for the authoritative extractor."""

    def test_prefers_nested_success_response_id(self):
        """Happy path: nested id wins when both are present."""
        assert extract_order_id({
            "success_response": {"order_id": "nested-1"},
            "order_id": "top-2",
        }) == "nested-1"

    def test_falls_back_to_top_level_id(self):
        """Happy path: top-level id used when nested is absent."""
        assert extract_order_id({"order_id": "top-1"}) == "top-1"
        assert extract_order_id({
            "success_response": {},
            "order_id": "top-1",
        }) == "top-1"

    def test_missing_id_returns_empty_string(self):
        """Edge case: no id anywhere returns '' (caller raises)."""
        assert extract_order_id({}) == ""
        assert extract_order_id({"success_response": {}}) == ""
        assert extract_order_id({"success_response": None}) == ""

    def test_non_dict_input_returns_empty_string(self):
        """Edge case: None/str/list never raise, return ''."""
        assert extract_order_id(None) == ""
        assert extract_order_id("abc-123") == ""
        assert extract_order_id(["abc-123"]) == ""


class TestOrderIdSingleSource:
    """Parity: no divergent private copies of the extraction."""

    def test_realmoney_audit_has_no_private_extractor(self):
        """Failure (pre-fix): audit carried _extract_order_id."""
        assert not hasattr(audit_mod, "_extract_order_id")


class TestBuildPendingOrder:
    """Coverage for the shared PendingOrder constructor."""

    def _args(self, **overrides):
        args = {
            "position": SimpleNamespace(id=11),
            "bot": SimpleNamespace(id=22),
            "order_id": "OID-1",
            "product_id": "ETH-USD",
            "side": "SELL",
            "limit_price": 2500.0,
            "quote_amount": 100.0,
            "base_amount": 0.04,
            "trade_type": "limit_close",
        }
        args.update(overrides)
        return args

    def test_maps_all_fields_with_sensible_defaults(self):
        """Happy path: common LIMIT/pending fields set, post-only off."""
        row = build_pending_order(**self._args())
        assert row.position_id == 11
        assert row.bot_id == 22
        assert row.order_id == "OID-1"
        assert row.product_id == "ETH-USD"
        assert row.side == "SELL"
        assert row.order_type == "LIMIT"
        assert row.status == "pending"
        assert row.limit_price == 2500.0
        assert row.quote_amount == 100.0
        assert row.base_amount == 0.04
        assert row.trade_type == "limit_close"
        assert row.is_post_only is False
        assert row.created_at is not None

    def test_post_only_flag_passes_through(self):
        """Edge case: post-only placement preserved."""
        row = build_pending_order(**self._args(is_post_only=True))
        assert row.is_post_only is True

    def test_audit_status_uses_shared_semantics(self):
        """Behavioral: audit status agrees with the shared extractor."""
        assert audit_mod._extract_status({"success_response": {"order_id": "x"}}) == "success"
        assert audit_mod._extract_status({"order_id": "x"}) == "success"
        assert audit_mod._extract_status({"error": "boom"}) == "failed"
        assert audit_mod._extract_status(None) == "unknown"
        assert audit_mod._extract_status({}) == "unknown"
