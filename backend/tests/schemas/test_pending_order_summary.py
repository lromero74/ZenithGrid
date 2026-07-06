"""PendingOrderSummary.from_pending — the authoritative mapping of a live limit
order to its UI labels (order kind, resting side, fill %)."""
import types

from app.schemas.position import PendingOrderSummary


def _po(**kw):
    base = dict(trade_type="limit_close", side="SELL", is_post_only=True,
                limit_price=0.02, base_amount=1.0, filled_base_amount=0.0,
                remaining_base_amount=1.0, status="pending")
    base.update(kw)
    return types.SimpleNamespace(**base)


def test_exit_sell_rests_on_ask():
    s = PendingOrderSummary.from_pending(_po(trade_type="limit_close", side="SELL"))
    assert s.order_kind == "Exit"
    assert s.resting_side == "ask"
    assert s.is_post_only is True


def test_entry_buy_rests_on_bid():
    s = PendingOrderSummary.from_pending(_po(trade_type="initial", side="BUY", is_post_only=False))
    assert s.order_kind == "Entry"
    assert s.resting_side == "bid"
    assert s.is_post_only is False


def test_safety_order_number_label():
    s = PendingOrderSummary.from_pending(_po(trade_type="safety_order_3", side="BUY"))
    assert s.order_kind == "Safety #3"


def test_partial_fill_percentage():
    """Edge: 0.4 of 1.0 filled → 40%."""
    s = PendingOrderSummary.from_pending(
        _po(status="partially_filled", filled_base_amount=0.4, remaining_base_amount=0.6)
    )
    assert s.fill_pct == 40.0
    assert s.filled_base == 0.4
    assert s.remaining_base == 0.6


def test_zero_total_is_not_divide_by_zero():
    """Failure guard: a zero-size order → 0% (no ZeroDivisionError)."""
    s = PendingOrderSummary.from_pending(
        _po(base_amount=0.0, filled_base_amount=0.0, remaining_base_amount=0.0)
    )
    assert s.fill_pct == 0.0
