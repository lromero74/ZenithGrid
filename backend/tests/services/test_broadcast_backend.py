"""
Tests for app/services/broadcast_backend.py

TDD: these tests are written BEFORE implementation and must initially FAIL
with ModuleNotFoundError: No module named 'app.services.broadcast_backend'.

Covers:
- InProcessBroadcast.broadcast() delegates to manager.broadcast() — no user_id
- InProcessBroadcast.broadcast() delegates with user_id
- InProcessBroadcast.send_to_user() delegates to manager
- InProcessBroadcast.send_to_room() delegates with exclude_user
- InProcessBroadcast.broadcast_order_fill() delegates to manager
- Module-level singleton exists and is InProcessBroadcast
- broadcast_backend satisfies BroadcastBackend Protocol (isinstance check)
- RedisBroadcast is importable and raises NotImplementedError on all methods
- InProcessBroadcast accepts injected manager (not global)
"""
import pytest
from unittest.mock import AsyncMock, MagicMock


class TestInProcessBroadcast:

    @pytest.mark.asyncio
    async def test_broadcast_no_user_delegates(self):
        """Happy path: broadcast(message) with no user_id delegates to manager.broadcast()."""
        from app.services.broadcast_backend import InProcessBroadcast
        mock_manager = MagicMock()
        mock_manager.broadcast = AsyncMock()

        backend = InProcessBroadcast(mock_manager)
        msg = {"type": "ping"}
        await backend.broadcast(msg)

        mock_manager.broadcast.assert_awaited_once_with(msg, user_id=None)

    @pytest.mark.asyncio
    async def test_broadcast_with_user_id_delegates(self):
        """Happy path: broadcast(message, user_id=42) delegates with user_id."""
        from app.services.broadcast_backend import InProcessBroadcast
        mock_manager = MagicMock()
        mock_manager.broadcast = AsyncMock()

        backend = InProcessBroadcast(mock_manager)
        msg = {"type": "update"}
        await backend.broadcast(msg, user_id=42)

        mock_manager.broadcast.assert_awaited_once_with(msg, user_id=42)

    @pytest.mark.asyncio
    async def test_send_to_user_delegates(self):
        """Happy path: send_to_user() delegates to manager.send_to_user()."""
        from app.services.broadcast_backend import InProcessBroadcast
        mock_manager = MagicMock()
        mock_manager.send_to_user = AsyncMock()

        backend = InProcessBroadcast(mock_manager)
        msg = {"type": "notification"}
        await backend.send_to_user(7, msg)

        mock_manager.send_to_user.assert_awaited_once_with(7, msg)

    @pytest.mark.asyncio
    async def test_send_to_room_delegates(self):
        """Happy path: send_to_room() delegates to manager.send_to_room() with exclude_user."""
        from app.services.broadcast_backend import InProcessBroadcast
        mock_manager = MagicMock()
        mock_manager.send_to_room = AsyncMock()

        backend = InProcessBroadcast(mock_manager)
        players = {1, 2, 3}
        msg = {"type": "game_state"}
        await backend.send_to_room(players, msg, exclude_user=2)

        mock_manager.send_to_room.assert_awaited_once_with(players, msg, exclude_user=2)

    @pytest.mark.asyncio
    async def test_send_to_room_no_exclude(self):
        """Edge case: send_to_room() with no exclude_user passes exclude_user=None."""
        from app.services.broadcast_backend import InProcessBroadcast
        mock_manager = MagicMock()
        mock_manager.send_to_room = AsyncMock()

        backend = InProcessBroadcast(mock_manager)
        players = {1, 2}
        msg = {"type": "start"}
        await backend.send_to_room(players, msg)

        mock_manager.send_to_room.assert_awaited_once_with(players, msg, exclude_user=None)

    @pytest.mark.asyncio
    async def test_broadcast_order_fill_delegates(self):
        """Happy path: broadcast_order_fill() delegates to manager.broadcast_order_fill()."""
        from app.services.broadcast_backend import InProcessBroadcast
        from app.services.websocket_manager import OrderFillEvent
        mock_manager = MagicMock()
        mock_manager.broadcast_order_fill = AsyncMock()

        backend = InProcessBroadcast(mock_manager)
        event = OrderFillEvent(
            fill_type="sell_order",
            product_id="BTC-USD",
            bot_name="Alpha Bot",
            base_amount=0.001,
            quote_amount=100.0,
            price=100_000.0,
            position_id=5,
            user_id=1,
        )
        await backend.broadcast_order_fill(event)

        mock_manager.broadcast_order_fill.assert_awaited_once_with(event)


class TestModuleSingleton:

    def test_module_singleton_default_delegate_is_inprocess(self):
        """The singleton is a swappable proxy whose default delegate is
        InProcessBroadcast (startup swaps the delegate to RedisBroadcast)."""
        from app.services.broadcast_backend import broadcast_backend, InProcessBroadcast
        assert isinstance(broadcast_backend._backend, InProcessBroadcast)

    def test_singleton_satisfies_protocol(self):
        """Happy path: broadcast_backend isinstance check passes BroadcastBackend Protocol."""
        from app.services.broadcast_backend import broadcast_backend, BroadcastBackend
        assert isinstance(broadcast_backend, BroadcastBackend)

    def test_set_backend_swaps_delegate_in_place(self):
        """Swapping the delegate is honoured by importers that bound the proxy."""
        from app.services.broadcast_backend import (
            broadcast_backend, InProcessBroadcast, RedisBroadcast,
        )
        original = broadcast_backend._backend
        try:
            broadcast_backend.set_backend(RedisBroadcast())
            assert isinstance(broadcast_backend._backend, RedisBroadcast)
        finally:
            broadcast_backend.set_backend(original)
        assert isinstance(broadcast_backend._backend, InProcessBroadcast)

    def test_getattr_does_not_recurse_when_backend_missing(self):
        """A proxy with no _backend (e.g. pre-__init__ copy) raises AttributeError
        rather than recursing forever via __getattr__."""
        from app.services.broadcast_backend import _BroadcastProxy
        bare = _BroadcastProxy.__new__(_BroadcastProxy)  # __init__ NOT called
        # A name NOT defined on the proxy routes through __getattr__ -> would recurse
        # on self._backend without the guard. Expect AttributeError, not RecursionError.
        with pytest.raises(AttributeError):
            bare.some_backend_only_helper  # noqa: B018 — triggers __getattr__

    def test_inprocess_accepts_injected_manager(self):
        """Edge case: InProcessBroadcast can be constructed with a custom manager."""
        from app.services.broadcast_backend import InProcessBroadcast
        custom_manager = MagicMock()
        backend = InProcessBroadcast(custom_manager)
        assert backend._manager is custom_manager


class TestRedisBroadcast:

    @pytest.mark.asyncio
    async def test_redis_broadcast_is_importable(self):
        """Happy path: RedisBroadcast class is importable."""
        from app.services.broadcast_backend import RedisBroadcast
        assert RedisBroadcast is not None

    def test_redis_broadcast_satisfies_protocol(self):
        """Edge case: RedisBroadcast also satisfies BroadcastBackend Protocol."""
        from app.services.broadcast_backend import RedisBroadcast, BroadcastBackend
        assert isinstance(RedisBroadcast(), BroadcastBackend)
