"""Tests for backend/app/trading_engine/order_submit.py shared primitives.

extract_order_id is the single authoritative order-id extraction every
submission path must use (success_response.order_id first, then top-level
order_id, else ""). Includes the parity check that realmoney_audit does
not carry its own divergent copy.
"""


from app.services import realmoney_audit as audit_mod
from app.trading_engine.order_submit import extract_order_id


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

    def test_audit_status_uses_shared_semantics(self):
        """Behavioral: audit status agrees with the shared extractor."""
        assert audit_mod._extract_status({"success_response": {"order_id": "x"}}) == "success"
        assert audit_mod._extract_status({"order_id": "x"}) == "success"
        assert audit_mod._extract_status({"error": "boom"}) == "failed"
        assert audit_mod._extract_status(None) == "unknown"
        assert audit_mod._extract_status({}) == "unknown"
