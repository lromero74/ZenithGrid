"""Deterministic seed data for the parity suite.

Fixed ids, emails, and timestamps so both backends see byte-identical data.
Grows as routes are ported: add the rows a new scenario needs here.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

T0 = datetime(2026, 9, 1, 12, 0, 0)
PASSWORD = "Parity-Passw0rd!"

ADMIN_ID, USER_ID, INACTIVE_ID, OTHER_ID, BULK_REVOKED_ID, EXPIRED_MEMBER_ID = 1, 2, 3, 4, 5, 6
BLOCKED_TARGET_ID = 7
USER_ACCOUNT, ADMIN_ACCOUNT, INACTIVE_ACCOUNT = 1, 2, 3
USER_BOT, ADMIN_BOT, USER_BOT_NO_ACCOUNT = 10, 11, 12
FAR_FUTURE = datetime(2099, 1, 1)
PAST = datetime(2020, 1, 1)
REVOKED_JTI = "parity-revoked-jti"
SESSION_OK, SESSION_EXPIRED, SESSION_ENDED = (
    "00000000-0000-4000-8000-000000000001",
    "00000000-0000-4000-8000-000000000002",
    "00000000-0000-4000-8000-000000000003",
)
GAME_CHESS, GAME_CHECKERS = "chess", "checkers"


async def _populate(url: str) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.models import User
    from app.services.auth_helpers import hash_password

    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": "auth,trading,reporting,social,content,system,public"}},
    )
    hashed = hash_password(PASSWORD)
    async with AsyncSession(engine) as db:
        for uid, email, superuser, active in (
            (ADMIN_ID, "admin@parity.test", True, True),
            (USER_ID, "user@parity.test", False, True),
            (INACTIVE_ID, "inactive@parity.test", False, False),
            (OTHER_ID, "other@parity.test", False, True),
            (BULK_REVOKED_ID, "bulk@parity.test", False, True),
            (EXPIRED_MEMBER_ID, "expired@parity.test", False, True),
            (BLOCKED_TARGET_ID, "blockedtarget@parity.test", False, True),
        ):
            db.add(User(
                id=uid, email=email, hashed_password=hashed, is_active=active,
                is_superuser=superuser, display_name=email.split("@")[0],
                email_verified=True, email_verified_at=T0, mfa_email_enabled=False,
                terms_accepted_at=T0, created_at=T0, updated_at=T0,
            ))
        await db.commit()
        from sqlalchemy import text

        # Donation goal quarter bounds computed from real "now" (the route
        # itself uses utcnow()), so the in/out-of-quarter rows below stay
        # correctly classified no matter when the parity suite runs.
        from app.utils.timeutil import utcnow as _utcnow

        now = _utcnow()
        quarter = (now.month - 1) // 3 + 1
        quarter_start_month = (quarter - 1) * 3 + 1
        quarter_start = datetime(now.year, quarter_start_month, 1)
        in_quarter = quarter_start + timedelta(days=3)
        in_quarter_2 = in_quarter + timedelta(hours=1)
        in_quarter_3 = in_quarter + timedelta(hours=2)
        before_quarter = quarter_start - timedelta(days=3)

        stmts = [
            # Bulk revocation: every token issued before 2099 is dead for user 5.
            f"UPDATE auth.users SET tokens_valid_after = '{FAR_FUTURE}' WHERE id = {BULK_REVOKED_ID}",
            f"UPDATE auth.users SET last_login_at = '{T0}', last_seen_history_count = 7 WHERE id = {USER_ID}",
            # RBAC: user 2 -> 2 groups -> roles -> permissions (overlapping on purpose).
            "INSERT INTO auth.permissions (id, name, description) VALUES "
            "(1, 'bots:read', 'Read bots'), (2, 'bots:write', NULL), (3, 'reports:read', 'Reports'), "
            "(4, 'games:play', NULL), (5, 'social:chat', NULL), (6, 'games:multiplayer', NULL), "
            "(7, 'admin:users', NULL)",
            f"INSERT INTO auth.roles (id, name, description, is_system, requires_mfa, created_at) VALUES "
            f"(1, 'trader', 'Trades', true, false, '{T0}'), (2, 'viewer', NULL, false, true, '{T0}')",
            f"INSERT INTO auth.groups (id, name, description, is_system, created_at) VALUES "
            f"(1, 'Traders', 'People who trade', true, '{T0}'), (2, 'Observers', NULL, false, '{T0}')",
            # Trader role (user 2) also gets games:multiplayer + admin:users so
            # game-history/donations-admin happy paths and the viewer role
            # (user 4: bots:read + games:play only) exercise the 403 branch.
            "INSERT INTO auth.role_permissions (role_id, permission_id) VALUES "
            "(1,1),(1,2),(1,3),(1,5),(1,6),(1,7),(2,1),(2,4)",
            "INSERT INTO auth.group_roles (group_id, role_id) VALUES (1,1),(2,2)",
            f"INSERT INTO auth.user_groups (user_id, group_id) VALUES ({USER_ID},1),({USER_ID},2),({OTHER_ID},2)",
            f"INSERT INTO auth.revoked_tokens (jti, user_id, revoked_at, expires_at) VALUES "
            f"('{REVOKED_JTI}', {USER_ID}, '{T0}', '{FAR_FUTURE}')",
            f"INSERT INTO auth.active_sessions (user_id, session_id, created_at, expires_at, is_active) VALUES "
            f"({USER_ID}, '{SESSION_OK}', '{T0}', '{FAR_FUTURE}', true), "
            f"({USER_ID}, '{SESSION_EXPIRED}', '{T0}', '{PAST}', true), "
            f"({USER_ID}, '{SESSION_ENDED}', '{T0}', '{FAR_FUTURE}', false)",
            # Chat: user 2 is in channels 1 (read up to T0) and 2 (never read);
            # channel 3 excludes user 2. Deleted and pre-T0 messages don't count.
            f"INSERT INTO social.chat_channels (id, type, name, created_by, created_at, updated_at) VALUES "
            f"(1, 'dm', NULL, {USER_ID}, '{T0}', '{T0}'), (2, 'group', 'Traders', {ADMIN_ID}, '{T0}', '{T0}'), "
            f"(3, 'group', 'Admins', {ADMIN_ID}, '{T0}', '{T0}'), (4, 'group', 'Quiet', {ADMIN_ID}, '{T0}', '{T0}')",
            f"INSERT INTO social.chat_channel_members (id, channel_id, user_id, role, last_read_at, joined_at) VALUES "
            f"(1, 1, {USER_ID}, 'member', '{T0}', '{T0}'), (2, 1, {OTHER_ID}, 'member', NULL, '{T0}'), "
            f"(3, 2, {USER_ID}, 'member', NULL, '{T0}'), (4, 3, {ADMIN_ID}, 'admin', NULL, '{T0}'), "
            f"(5, 4, {USER_ID}, 'member', NULL, '{T0}')",
            "INSERT INTO social.chat_messages (id, channel_id, sender_id, content, deleted_at, created_at) VALUES "
            f"(1, 1, {OTHER_ID}, 'old', NULL, '2026-08-31 12:00:00'), "
            f"(2, 1, {OTHER_ID}, 'new1', NULL, '2026-09-02 12:00:00'), "
            f"(3, 1, {OTHER_ID}, 'new2', NULL, '2026-09-03 12:00:00'), "
            f"(4, 1, {OTHER_ID}, 'gone', '2026-09-03 13:00:00', '2026-09-03 12:30:00'), "
            f"(5, 2, {ADMIN_ID}, 'a', NULL, '2026-09-02 09:00:00'), "
            f"(6, 2, {ADMIN_ID}, 'b', NULL, '2026-09-02 10:00:00'), "
            f"(7, 3, {ADMIN_ID}, 'secret', NULL, '2026-09-02 10:00:00')",
            "SELECT setval('social.chat_channels_id_seq', 100)",
            "SELECT setval('social.chat_channel_members_id_seq', 100)",
            "SELECT setval('social.chat_messages_id_seq', 100)",
            # Accounts (no exchange keys, ever: see safety.py) and sharing:
            # user 4 is an active shadow on user 2's account; user 6's
            # membership expired.
            f"INSERT INTO trading.accounts (id, user_id, name, type, is_default, is_active, exchange, "
            f"created_at, updated_at, is_paper_trading) VALUES "
            f"({USER_ACCOUNT}, {USER_ID}, 'User CB', 'cex', true, true, 'coinbase', '{T0}', '{T0}', false), "
            f"({ADMIN_ACCOUNT}, {ADMIN_ID}, 'Admin Paper', 'cex', true, true, 'paper', '{T0}', '{T0}', true), "
            f"({INACTIVE_ACCOUNT}, {USER_ID}, 'Old DEX', 'dex', false, false, NULL, '{T0}', '{T0}', false)",
            f"UPDATE trading.accounts SET wallet_address = '0x1234567890abcdef1234567890abcdef12345678', "
            f"chain_id = 1, wallet_type = 'metamask' WHERE id = {INACTIVE_ACCOUNT}",
            f"INSERT INTO auth.account_memberships (id, account_id, user_id, role, invited_by_user_id, "
            f"joined_at, expires_at) VALUES "
            f"(1, {USER_ACCOUNT}, {OTHER_ID}, 'shadow', {USER_ID}, '{T0}', NULL), "
            f"(2, {USER_ACCOUNT}, {EXPIRED_MEMBER_ID}, 'manager', {USER_ID}, '{T0}', '{PAST}')",
            # Sharing invitations for account 1: one pending, plus one of each
            # terminal state (accepted/declined/revoked/expired) that the
            # owner-only pending list must exclude.
            "INSERT INTO auth.account_invitations (id, account_id, invited_email, invited_by_user_id, "
            "role, token, expires_at, accepted_at, declined_at, revoked_at, created_at) VALUES "
            f"(1, {USER_ACCOUNT}, 'pending@parity.test', {USER_ID}, 'shadow', "
            f"'00000000000000000000000000000001', '{FAR_FUTURE}', NULL, NULL, NULL, '{T0}'), "
            f"(2, {USER_ACCOUNT}, 'accepted@parity.test', {USER_ID}, 'manager', "
            f"'00000000000000000000000000000002', '{FAR_FUTURE}', '{T0}', NULL, NULL, '{T0}'), "
            f"(3, {USER_ACCOUNT}, 'declined@parity.test', {USER_ID}, 'shadow', "
            f"'00000000000000000000000000000003', '{FAR_FUTURE}', NULL, '{T0}', NULL, '{T0}'), "
            f"(4, {USER_ACCOUNT}, 'revoked@parity.test', {USER_ID}, 'shadow', "
            f"'00000000000000000000000000000004', '{FAR_FUTURE}', NULL, NULL, '{T0}', '{T0}'), "
            f"(5, {USER_ACCOUNT}, 'stale@parity.test', {USER_ID}, 'shadow', "
            f"'00000000000000000000000000000005', '{PAST}', NULL, NULL, NULL, '{T0}')",
            # Speculative-weights proposals for the admin on their own account:
            # a newer pending row and an older decided one (reverse-chronological
            # list must return pending first).
            "INSERT INTO trading.speculative_weights_proposals (id, user_id, account_id, status, "
            "algorithm, sample_size, overall_win_rate_pct, baseline_weights, proposed_weights, "
            "divergence_pp, reason, created_at, decided_at) VALUES "
            f"(1, {ADMIN_ID}, {ADMIN_ACCOUNT}, 'applied', 'sharpe', 40, 62.5, "
            f"'{{\"trend\": 0.6, \"mean\": 0.4}}', '{{\"trend\": 0.7, \"mean\": 0.3}}', "
            f"3.25, 'first pass', '2026-09-02 10:00:00', '2026-09-02 11:00:00'), "
            f"(2, {ADMIN_ID}, {ADMIN_ACCOUNT}, 'pending', 'sharpe', 55, 64.0, "
            f"'{{\"trend\": 0.7, \"mean\": 0.3}}', '{{\"trend\": 0.75, \"mean\": 0.25}}', "
            f"NULL, NULL, '2026-09-05 10:00:00', NULL)",
            # Bots (created stopped: dev bots must never run).
            f"INSERT INTO trading.bots (id, user_id, name, account_id, exchange_type, strategy_type, "
            f"strategy_config, product_id, product_ids, is_active, created_at, updated_at) VALUES "
            f"({USER_BOT}, {USER_ID}, 'User DCA', {USER_ACCOUNT}, 'cex', 'indicator_based', '{{}}', "
            f"'ETH-USD', '[\"ETH-USD\", \"BTC-USD\"]', false, '{T0}', '{T0}'), "
            f"({ADMIN_BOT}, {ADMIN_ID}, 'Admin Grid', {ADMIN_ACCOUNT}, 'cex', 'grid', '{{}}', "
            f"'BTC-USD', '[\"BTC-USD\"]', false, '{T0}', '{T0}'), "
            f"({USER_BOT_NO_ACCOUNT}, {USER_ID}, 'Orphan', NULL, 'cex', 'indicator_based', '{{}}', "
            f"'SOL-USD', '[\"SOL-USD\"]', false, '{T0}', '{T0}')",
            # AI bot logs: mixed products/positions/times, JSON context, NULLs.
            "INSERT INTO system.ai_bot_logs (id, bot_id, position_id, timestamp, thinking, decision, "
            "confidence, current_price, position_status, product_id, context) VALUES "
            f"(1, {USER_BOT}, NULL, '2026-09-01 10:00:00', 'watching', 'hold', 55.5, 2500.25, 'none', "
            "'ETH-USD', '{\"rsi\": 41.2, \"notes\": [\"a\", \"b\"]}'), "
            f"(2, {USER_BOT}, 7, '2026-09-01 11:30:00.123456', 'entry', 'buy', 80, 2490.1, 'open', "
            "'ETH-USD', NULL), "
            f"(3, {USER_BOT}, NULL, '2026-09-02 09:15:00', 'btc view', 'hold', NULL, NULL, NULL, "
            "'BTC-USD', '{}'), "
            f"(4, {USER_BOT}, 7, '2026-09-03 08:00:00', 'exit', 'sell', 91.25, 2610, 'closed', 'ETH-USD', "
            "'{\"pnl\": 4.2}'), "
            f"(5, {ADMIN_BOT}, NULL, '2026-09-02 12:00:00', 'grid', 'hold', 1, 60000, NULL, 'BTC-USD', NULL)",
            # Positions: user 2 (account 1) open+closed, admin (account 2).
            # Configs cover snapshot / no-snapshot (bot config) / fixed / pct.
            "INSERT INTO trading.positions (id, bot_id, account_id, user_id, user_attempt_number, "
            "user_deal_number, product_id, status, opened_at, closed_at, direction, exchange_type, "
            "strategy_config_snapshot, initial_quote_balance, max_quote_allowed, total_quote_spent, "
            "total_base_acquired, average_buy_price, sell_price, total_quote_received, profit_quote, "
            "profit_percentage, btc_usd_price_at_open, btc_usd_price_at_close, profit_usd, "
            "last_error_message, last_error_timestamp, notes, closing_via_limit, limit_close_order_id, "
            "exit_reason, entry_fees_quote, exit_fees_quote, exit_source, execution_override, safety_order_plan) "
            "VALUES "
            f"(101, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 1, 1, 'ETH-USD', 'open', '2026-09-01 10:00:00', NULL, "
            "'long', 'cex', '{\"base_order_type\": \"fixed\", \"base_order_fixed\": 10, \"max_safety_orders\": 3, "
            "\"safety_order_percentage\": 100, \"safety_order_volume_scale\": 1.5, \"take_profit_percentage\": 2, "
            "\"secret_internal_knob\": 7}', 100.0, 47.5, 30.0, 0.012, 2500.0, NULL, NULL, NULL, NULL, 60000.0, NULL, "
            "NULL, 'Insufficient funds', '2026-09-01 10:05:00', 'watch this', true, 'LIMIT-1', NULL, 0.12, 0.0, NULL, "
            "'post_only', '{\"levels\": [1, 2], \"atr\": 0.45858801605624405, \"atr_pct\": 9.853159660007803, "
            "\"price\": 0.0036912742344932907, \"tiny\": 3.8719181737965805e-07}'), "
            f"(102, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 2, NULL, 'BTC-USD', 'open', '2026-09-02 10:00:00', NULL, "
            "'long', 'cex', NULL, 200.0, 200.0, 20.0, 0.0003, 66000.0, NULL, NULL, NULL, NULL, 61000.0, NULL, NULL, "
            "NULL, NULL, NULL, false, NULL, NULL, 0.05, 0.0, NULL, NULL, NULL), "
            f"(103, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 3, 2, 'SOL-USD', 'closed', '2026-08-20 10:00:00', "
            "'2026-08-25 12:00:00', 'long', 'cex', '{\"take_profit_percentage\": 1.5}', 50.0, 50.0, 50.0, 0.3, "
            "166.0, 170.5, 51.15, 1.15, 2.3, 59000.0, 59500.0, 1.15, NULL, NULL, NULL, false, NULL, 'take_profit', "
            "0.1, 0.1, 'engine', NULL, NULL), "
            f"(104, NULL, {USER_ACCOUNT}, {USER_ID}, 4, NULL, 'DOGE-USD', 'open', '2026-09-03 10:00:00', NULL, "
            "'long', 'cex', '{}', 10.0, 10.0, 0.0, 0.0, 0.0, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, "
            "NULL, false, NULL, NULL, 0.0, 0.0, NULL, NULL, NULL), "
            f"(105, {ADMIN_BOT}, {ADMIN_ACCOUNT}, {ADMIN_ID}, 1, 1, 'BTC-USD', 'open', '2026-09-01 09:00:00', NULL, "
            "'long', 'cex', NULL, 500.0, 500.0, 100.0, 0.0016, 62000.0, NULL, NULL, NULL, NULL, 62000.0, NULL, NULL, "
            "NULL, NULL, NULL, false, NULL, NULL, 0.0, 0.0, NULL, NULL, NULL)",
            "UPDATE trading.bots SET strategy_config = '{\"base_order_type\": \"percentage\", "
            "\"max_safety_orders\": 2, \"safety_order_percentage\": 50}' WHERE id = 10",
            "INSERT INTO trading.trades (id, position_id, timestamp, side, quote_amount, base_amount, price, "
            "trade_type, order_id, dca_levels, fee_quote) VALUES "
            "(1, 101, '2026-09-01 10:00:00', 'buy', 10.0, 0.004, 2500.0, 'initial', 'o1', 1, 0.04), "
            "(2, 101, '2026-09-01 11:00:00', 'buy', 20.0, 0.008, 2450.0, 'dca', 'o2', 2, 0.08), "
            "(3, 102, '2026-09-02 10:00:00', 'buy', 20.0, 0.0003, 66000.0, 'initial', 'o3', 1, 0.05), "
            "(4, 103, '2026-08-20 10:00:00', 'buy', 50.0, 0.3, 166.0, 'initial', 'o4', 1, 0.1), "
            "(5, 103, '2026-08-25 12:00:00', 'sell', 51.15, 0.3, 170.5, 'sell', 'o5', 1, 0.1), "
            "(6, 105, '2026-09-01 09:00:00', 'buy', 100.0, 0.0016, 62000.0, 'initial', 'o6', 1, 0.0)",
            "INSERT INTO trading.pending_orders (id, position_id, bot_id, order_id, product_id, side, order_type, "
            "limit_price, quote_amount, base_amount, trade_type, status, created_at, filled_base_amount, "
            "remaining_base_amount, reserved_amount_quote, reserved_amount_base, time_in_force, is_manual, "
            "is_post_only) VALUES "
            f"(1, 101, {USER_BOT}, 'LIMIT-1', 'ETH-USD', 'SELL', 'limit', 2600.0, 31.2, 0.012, 'limit_close', "
            f"'partially_filled', '{T0}', 0.004, 0.008, 0.0, 0.012, 'GTC', true, true), "
            f"(2, 101, {USER_BOT}, 'SO-3', 'ETH-USD', 'BUY', 'limit', 2300.0, 22.5, 0.0098, 'safety_order_3', "
            f"'pending', '{T0}', NULL, NULL, 22.5, 0.0, 'GTC', false, false), "
            f"(3, 102, {USER_BOT}, 'SO-1', 'BTC-USD', 'BUY', 'limit', 64000.0, 10.0, NULL, 'dca', "
            f"'filled', '{T0}', 0.00015, 0.0, 0.0, 0.0, 'GTC', false, false)",
            "INSERT INTO trading.blacklisted_coins (id, user_id, symbol, reason, created_at, exchange) VALUES "
            f"(1, NULL, 'ETH', '[APPROVED] blue chip', '{T0}', NULL), "
            f"(2, NULL, 'DOGE', 'rug risk', '{T0}', NULL), "
            f"(3, {USER_ID}, 'SOL', '[MEME] my override', '{T0}', NULL), "
            f"(4, {OTHER_ID}, 'BTC', '[QUESTIONABLE] not mine', '{T0}', NULL)",
            # Bug-regression rows (v3.54.10, fixed in both backends):
            # LINK override inserted BEFORE the global row; ETH also carries a
            # Binance-only rating; 107 has a fully filled limit close.
            "INSERT INTO trading.positions (id, bot_id, account_id, user_id, product_id, status, opened_at, "
            "exchange_type, strategy_config_snapshot, initial_quote_balance, max_quote_allowed, total_quote_spent, "
            "total_base_acquired, average_buy_price, closing_via_limit, limit_close_order_id, entry_fees_quote, "
            "exit_fees_quote) VALUES "
            f"(106, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 'LINK-USD', 'open', '2026-09-04 10:00:00', 'cex', "
            "'{\"max_safety_orders\": 0}', 30.0, 30.0, 10.0, 1.0, 10.0, false, NULL, 0.0, 0.0), "
            f"(107, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 'AVAX-USD', 'open', '2026-09-04 11:00:00', 'cex', "
            "NULL, 30.0, 30.0, 25.0, 1.0, 25.0, true, 'LIMIT-2', 0.0, 0.0)",
            f"INSERT INTO trading.blacklisted_coins (id, user_id, symbol, reason, created_at, exchange) VALUES "
            f"(5, {USER_ID}, 'LINK', '[MEME] my call', '{T0}', NULL), "
            f"(6, NULL, 'LINK', '[APPROVED] global', '{T0}', NULL), "
            f"(7, NULL, 'ETH', '[DELIST_RISK] binance only', '{T0}', 'binance')",
            "INSERT INTO trading.pending_orders (id, position_id, bot_id, order_id, product_id, side, order_type, "
            "limit_price, quote_amount, base_amount, trade_type, status, created_at, filled_base_amount, "
            "remaining_base_amount, reserved_amount_quote, reserved_amount_base, time_in_force, is_manual) VALUES "
            f"(4, 107, {USER_BOT}, 'LIMIT-2', 'AVAX-USD', 'SELL', 'limit', 26.0, 26.0, 1.0, 'limit_close', "
            f"'filled', '{T0}', 1.0, 0.0, 0.0, 1.0, 'GTC', true)",
            # Move pending order 1's tuple to the end of the heap: without an
            # ORDER BY, live_orders came back as [2, 1].
            "UPDATE trading.pending_orders SET reprice_count = 1 WHERE id = 1",
            "SELECT setval('trading.positions_id_seq', 1000)",
            "SELECT setval('trading.trades_id_seq', 1000)",
            "SELECT setval('trading.pending_orders_id_seq', 1000)",
            "SELECT setval('trading.blacklisted_coins_id_seq', 1000)",
            "SELECT setval('trading.accounts_id_seq', 100)",
            "SELECT setval('auth.account_memberships_id_seq', 100)",
            "SELECT setval('auth.account_invitations_id_seq', 100)",
            "SELECT setval('trading.speculative_weights_proposals_id_seq', 100)",
            "SELECT setval('trading.bots_id_seq', 100)",
            "SELECT setval('system.ai_bot_logs_id_seq', 100)",
            # Keep sequences ahead of the fixed ids.
            "SELECT setval('auth.users_id_seq', 100)",
            "SELECT setval('auth.groups_id_seq', 100)",
            "SELECT setval('auth.roles_id_seq', 100)",
            "SELECT setval('auth.permissions_id_seq', 100)",
            # Game history: user 2 has a chess win, a chess loss, and a
            # checkers win (each vs. exactly one opponent, so opponent_names
            # ordering is never ambiguous). User 6 only ever opposes user 2,
            # never appears in user 2's own filtered history.
            "INSERT INTO social.game_results (id, room_id, game_id, mode, started_at, finished_at, "
            "result_data, tournament_id) VALUES "
            "(201, 'room-201', 'chess', 'vs', '2026-09-10 10:00:00', '2026-09-10 10:15:00', "
            "'{\"note\": \"g1\"}', NULL), "
            "(202, 'room-202', 'chess', 'vs', '2026-09-11 10:00:00', '2026-09-11 10:20:00', NULL, NULL), "
            "(203, 'room-203', 'checkers', 'vs', '2026-09-12 10:00:00', '2026-09-12 10:05:00', NULL, NULL)",
            "INSERT INTO social.game_result_players (id, game_result_id, user_id, placement, score, "
            "is_winner, stats) VALUES "
            f"(1, 201, {USER_ID}, 1, 10, true, '{{\"streak\": 2}}'), "
            f"(2, 201, {EXPIRED_MEMBER_ID}, 2, 5, false, NULL), "
            f"(3, 202, {USER_ID}, 2, 3, false, NULL), "
            f"(4, 202, {EXPIRED_MEMBER_ID}, 1, 8, true, NULL), "
            f"(5, 203, {USER_ID}, 1, 20, true, NULL), "
            f"(6, 203, {EXPIRED_MEMBER_ID}, 2, 15, false, NULL)",
            "SELECT setval('social.game_results_id_seq', 1000)",
            "SELECT setval('social.game_result_players_id_seq', 1000)",
            # High scores: user 2 has one score per game_id (avoids any
            # ordering ambiguity from the Python route's unordered dict-build
            # loop); user 4's chess score must never leak into user 2's reply.
            "INSERT INTO social.game_high_scores (id, user_id, game_id, score, score_type, difficulty, "
            "updated_at) VALUES "
            f"(1, {USER_ID}, 'chess', 100, 'high_score', NULL, '{T0}'), "
            f"(2, {USER_ID}, 'checkers', 5, 'high_score', 'hard', '{T0}'), "
            f"(3, {OTHER_ID}, 'chess', 999, 'high_score', NULL, '{T0}')",
            "SELECT setval('social.game_high_scores_id_seq', 1000)",
            # Donations: fixed months for the admin list's status/month
            # filters, plus a quarter-relative pair for the goal endpoint
            # (one inside the current quarter, one just before it).
            "INSERT INTO reporting.donations (id, user_id, amount, currency, payment_method, "
            "tx_reference, donor_name, notes, status, confirmed_by, donation_date, created_at, "
            "updated_at) VALUES "
            f"(501, {USER_ID}, 50.0, 'USD', 'paypal', 'tx1', 'Alice', NULL, 'confirmed', {ADMIN_ID}, "
            f"'2026-08-15 10:00:00', '{T0}', '{T0}'), "
            f"(502, {OTHER_ID}, 25.0, 'USD', 'venmo', NULL, NULL, NULL, 'pending', NULL, "
            f"'2026-08-20 10:00:00', '{T0}', '{T0}'), "
            f"(503, NULL, 100.0, 'USD', 'check', NULL, 'Anonymous Donor', NULL, 'rejected', {ADMIN_ID}, "
            f"'2026-07-01 09:00:00', '{T0}', '{T0}'), "
            f"(504, {USER_ID}, 75.5, 'USD', 'paypal', 'tx4', NULL, 'note', 'confirmed', {ADMIN_ID}, "
            f"'2026-09-05 12:00:00', '{T0}', '{T0}')",
            "INSERT INTO reporting.donations (id, user_id, amount, currency, payment_method, "
            "tx_reference, donor_name, notes, status, confirmed_by, donation_date, created_at, "
            "updated_at) VALUES "
            f"(505, {USER_ID}, 40.0, 'USD', 'paypal', NULL, NULL, NULL, 'confirmed', NULL, "
            f"'{in_quarter}', '{T0}', '{T0}'), "
            f"(506, {OTHER_ID}, 10.5, 'USD', 'venmo', NULL, NULL, NULL, 'confirmed', NULL, "
            f"'{in_quarter_2}', '{T0}', '{T0}'), "
            f"(507, {USER_ID}, 999.0, 'USD', 'paypal', NULL, NULL, NULL, 'confirmed', NULL, "
            f"'{before_quarter}', '{T0}', '{T0}'), "
            f"(508, {USER_ID}, 500.0, 'USD', 'paypal', NULL, NULL, NULL, 'pending', NULL, "
            f"'{in_quarter_3}', '{T0}', '{T0}')",
            "SELECT setval('reporting.donations_id_seq', 1000)",
            "INSERT INTO system.settings (id, key, value, value_type, description, updated_at) VALUES "
            f"(1, 'donation_goal_quarterly', '250.5', 'float', 'Quarterly donation goal', '{T0}')",
            "SELECT setval('system.settings_id_seq', 100)",
            # Order history: user 2 sees rows 1-3 (own bot 10, account 1)
            # and row 5 (own bot 12, NULL account); user 4 sees rows 1-3 via
            # the account-1 shadow membership; admin sees row 4 only. Row 6
            # has a NULL bot (deleted bot) and is excluded by the inner join
            # in both backends. Distinct timestamps pin DESC ordering.
            "INSERT INTO trading.order_history (id, timestamp, bot_id, position_id, product_id, side, "
            "order_type, trade_type, quote_amount, base_amount, price, status, order_id, error_message) "
            "VALUES "
            f"(1, '2026-09-01 10:00:00', {USER_BOT}, 101, 'ETH-USD', 'BUY', 'MARKET', 'initial', 10.0, "
            "0.004, 2500.0, 'success', 'cb-1', NULL), "
            f"(2, '2026-09-02 11:00:00', {USER_BOT}, NULL, 'BTC-USD', 'BUY', 'MARKET', 'initial', 20.0, "
            "NULL, 66000.0, 'failed', NULL, 'Insufficient funds'), "
            f"(3, '2026-09-03 09:30:00.123456', {USER_BOT}, 103, 'SOL-USD', 'SELL', 'LIMIT', 'dca', 50.0, "
            "0.3, 170.5, 'canceled', 'cb-3', NULL), "
            f"(4, '2026-09-02 12:00:00', {ADMIN_BOT}, 105, 'BTC-USD', 'BUY', 'MARKET', 'initial', 100.0, "
            "0.0016, 62000.0, 'success', 'cb-4', NULL), "
            f"(5, '2026-09-04 08:00:00', {USER_BOT_NO_ACCOUNT}, NULL, 'DOGE-USD', 'BUY', 'MARKET', "
            "'initial', 5.0, NULL, 0.5, 'failed', NULL, 'Product not found'), "
            "(6, '2026-09-05 08:00:00', NULL, NULL, 'ETH-USD', 'BUY', 'MARKET', 'initial', 7.0, NULL, "
            "NULL, 'failed', NULL, 'orphaned')",
            "SELECT setval('trading.order_history_id_seq', 1000)",
            # Alert rules: user 2 owns three (one pinned to account 1, one
            # with a firing timestamp); admin owns one (scoping cases).
            "INSERT INTO system.alert_rules (id, user_id, account_id, rule_type, threshold, "
            "enabled, cooldown_minutes, notify_email, last_triggered_at, created_at) VALUES "
            f"(1, {USER_ID}, NULL, 'bot_inactivity_hours', 24, true, 360, false, NULL, '{T0}'), "
            f"(2, {USER_ID}, {USER_ACCOUNT}, 'account_drawdown_pct', 10.5, true, 60, true, '{T0}', '{T0}'), "
            f"(3, {USER_ID}, NULL, 'position_safety_orders_remaining', 2, false, 1440, false, NULL, '{T0}'), "
            f"(4, {ADMIN_ID}, NULL, 'bot_inactivity_hours', 48, true, 360, false, NULL, '{T0}')",
            "SELECT setval('system.alert_rules_id_seq', 100)",
            # Automation rules: user 2 owns two on account 1 (distinct
            # created_at so created_at-DESC order is deterministic); admin
            # owns one on account 2 (scoping cases).
            "INSERT INTO trading.automation_rules (id, user_id, account_id, name, description, "
            "trigger_type, trigger_config, action_type, action_config, enabled, last_fired_at, "
            "fire_count, created_at, updated_at) VALUES "
            f"(1, {USER_ID}, {USER_ACCOUNT}, 'Notify on check', 'daily ping', 'period_check', "
            f"'{{\"interval\": \"daily\"}}', 'send_notification', NULL, true, NULL, 0, '{T0}', '{T0}'), "
            f"(2, {USER_ID}, {USER_ACCOUNT}, 'Sell stale', NULL, 'holding_threshold', "
            f"'{{\"hours\": 72}}', 'sell_all_positions', '{{\"dry_run\": true}}', false, NULL, 3, "
            f"'2026-09-01 13:00:00', '2026-09-01 13:00:00'), "
            f"(3, {ADMIN_ID}, {ADMIN_ACCOUNT}, 'Admin rule', NULL, 'price_threshold', "
            f"'{{\"symbol\": \"BTC-USD\"}}', 'cancel_open_orders', NULL, true, NULL, 0, '{T0}', '{T0}')",
            "SELECT setval('trading.automation_rules_id_seq', 100)",
        ]
        stmts += _friends_seed_statements()
        stmts += _chat_invite_seed_statements()
        stmts += _tournament_seed_statements()
        stmts += _template_seed_statements()
        for stmt in stmts:
            await db.execute(text(stmt))
        await db.commit()
    await engine.dispose()


def _friends_seed_statements() -> list[str]:
    """Friends/requests/blocks for parity/test_friends.py.

    USER_ID is friends with EXPIRED_MEMBER_ID ("expired") and OTHER_ID
    ("other") — bidirectional rows, ordered by display_name to exercise the
    ORDER BY. USER_ID has one pending incoming request (from ADMIN_ID) and
    one pending outgoing request (to BULK_REVOKED_ID), plus one blocked user
    (BLOCKED_TARGET_ID). ADMIN_ID has none of the above (empty-result cases).
    """
    return [
        "INSERT INTO social.friendships (id, user_id, friend_id, created_at) VALUES "
        f"(1, {USER_ID}, {OTHER_ID}, '{T0}'), (2, {OTHER_ID}, {USER_ID}, '{T0}'), "
        f"(3, {USER_ID}, {EXPIRED_MEMBER_ID}, '{T0}'), (4, {EXPIRED_MEMBER_ID}, {USER_ID}, '{T0}')",
        "INSERT INTO social.friend_requests (id, from_user_id, to_user_id, created_at) VALUES "
        f"(1, {ADMIN_ID}, {USER_ID}, '{T0}'), (2, {USER_ID}, {BULK_REVOKED_ID}, '2026-09-01 13:00:00')",
        "INSERT INTO social.blocked_users (id, blocker_id, blocked_id, created_at) VALUES "
        f"(1, {USER_ID}, {BLOCKED_TARGET_ID}, '{T0}')",
        "SELECT setval('social.friendships_id_seq', 100)",
        "SELECT setval('social.friend_requests_id_seq', 100)",
        "SELECT setval('social.blocked_users_id_seq', 100)",
    ]


def _chat_invite_seed_statements() -> list[str]:
    """Chat + invitation rows for parity/test_chat.py and test_invitations.py.

    Channel 5 ('Owned') is user 2's owned group (member: user 4) so the
    owner-only branches (rename/delete/roles/pin/remove) have a target.
    Message 8 (user 2, pinned, reacted by user 4) and message 9 (user 4)
    cover edit/react/pin/delete-as-owner paths. Invitations 11-16 span every
    token state (pending/expired/accepted/revoked/declined/wrong-email).
    """
    PEND = "pend0000000000000000000000000001"
    EXPIRED = "expi0000000000000000000000000002"
    ACCEPTED = "acce0000000000000000000000000003"
    REVOKED = "revo0000000000000000000000000004"
    DECLINED = "decl0000000000000000000000000005"
    OTHER = "othe0000000000000000000000000006"
    return [
        f"INSERT INTO social.chat_channels (id, type, name, created_by, created_at, updated_at) VALUES "
        f"(5, 'group', 'Owned', {USER_ID}, '{T0}', '2026-09-05 12:00:00')",
        f"INSERT INTO social.chat_channel_members (id, channel_id, user_id, role, last_read_at, joined_at) VALUES "
        f"(6, 5, {USER_ID}, 'owner', NULL, '{T0}'), (7, 5, {OTHER_ID}, 'member', NULL, '{T0}')",
        "INSERT INTO social.chat_messages (id, channel_id, sender_id, content, deleted_at, created_at, "
        "is_pinned) VALUES "
        f"(8, 5, {USER_ID}, 'hello owned', NULL, '2026-09-04 12:00:00', true), "
        f"(9, 5, {OTHER_ID}, 'member here', NULL, '2026-09-04 13:00:00', false)",
        f"INSERT INTO social.chat_message_reactions (id, message_id, user_id, emoji, created_at) VALUES "
        f"(1, 8, {OTHER_ID}, '👍', '{T0}')",
        "SELECT setval('social.chat_message_reactions_id_seq', 100)",
        # Account-sharing invitations: id 11 pending for user 2, 12 expired,
        # 13 accepted, 14 revoked, 15 declined, 16 pending for user 4.
        # (Ids 1-5 belong to the accounts seed above.)
        "INSERT INTO auth.account_invitations (id, account_id, invited_email, invited_by_user_id, "
        "role, token, expires_at, accepted_at, declined_at, revoked_at, created_at) VALUES "
        f"(11, {USER_ACCOUNT}, 'user@parity.test', {ADMIN_ID}, 'manager', '{PEND}', "
        f"'{FAR_FUTURE}', NULL, NULL, NULL, '{T0}'), "
        f"(12, {USER_ACCOUNT}, 'user@parity.test', {ADMIN_ID}, 'shadow', '{EXPIRED}', "
        f"'{PAST}', NULL, NULL, NULL, '{T0}'), "
        f"(13, {USER_ACCOUNT}, 'user@parity.test', {ADMIN_ID}, 'manager', '{ACCEPTED}', "
        f"'{FAR_FUTURE}', '{T0}', NULL, NULL, '{T0}'), "
        f"(14, {USER_ACCOUNT}, 'user@parity.test', {ADMIN_ID}, 'shadow', '{REVOKED}', "
        f"'{FAR_FUTURE}', NULL, NULL, '{T0}', '{T0}'), "
        f"(15, {USER_ACCOUNT}, 'user@parity.test', {ADMIN_ID}, 'manager', '{DECLINED}', "
        f"'{FAR_FUTURE}', NULL, '{T0}', NULL, '{T0}'), "
        f"(16, {USER_ACCOUNT}, 'other@parity.test', {ADMIN_ID}, 'shadow', '{OTHER}', "
        f"'{FAR_FUTURE}', NULL, NULL, NULL, '{T0}')",
        "SELECT setval('auth.account_invitations_id_seq', 100)",
        "SELECT setval('auth.account_membership_events_id_seq', 100)",
    ]


def _tournament_seed_statements() -> list[str]:
    """Tournament rows for parity/test_tournaments.py.

    T1 ('Champions Cup', pending, creator user 2): players user 2, admin 1
    (score 150), other 4 (score 50); admin has already voted to delete, so
    one more vote (user 2) reaches the majority of 2 and deletes it.
    T2 ('Active Arena', active, creator admin 1): players admin 1, user 2,
    with a standing vote by user 2 (duplicate-vote 409 case); join/leave
    hit the already-started 400. T3 ('Duo Hunt', pending, creator user 2):
    only user 2 enrolled, so start hits the 2-player 400. T4 ('Old Cup',
    pending, creator user 2): user 2's row is archived, so the list hides it.
    T5 ('Big Cup', pending, creator admin 1): four players, no votes, so a
    single vote stays below the majority of 3 (deleted:false case).
    """
    return [
        "INSERT INTO social.tournaments (id, name, creator_id, game_ids, config, status, "
        "created_at, started_at, finished_at) VALUES "
        f"(1, 'Champions Cup', {USER_ID}, '[\"chess\", \"checkers\"]', NULL, 'pending', "
        f"'{T0}', NULL, NULL), "
        f"(2, 'Active Arena', {ADMIN_ID}, '[\"chess\"]', '{{\"rounds\": 3}}', 'active', "
        f"'2026-09-01 13:00:00', '{T0}', NULL), "
        f"(3, 'Duo Hunt', {USER_ID}, '[\"checkers\"]', NULL, 'pending', "
        f"'2026-09-02 12:00:00', NULL, NULL), "
        f"(4, 'Old Cup', {USER_ID}, '[\"chess\"]', NULL, 'pending', "
        f"'2026-08-01 12:00:00', NULL, NULL), "
        f"(5, 'Big Cup', {ADMIN_ID}, '[\"chess\", \"checkers\"]', NULL, 'pending', "
        f"'2026-09-03 12:00:00', NULL, NULL)",
        "INSERT INTO social.tournament_players (id, tournament_id, user_id, total_score, "
        "placement, archived, joined_at) VALUES "
        f"(1, 1, {USER_ID}, 100, NULL, false, '{T0}'), "
        f"(2, 1, {ADMIN_ID}, 150, 1, false, '{T0}'), "
        f"(3, 1, {OTHER_ID}, 50, NULL, false, '{T0}'), "
        f"(4, 2, {ADMIN_ID}, 200, 1, false, '{T0}'), "
        f"(5, 2, {USER_ID}, 120, NULL, false, '{T0}'), "
        f"(6, 3, {USER_ID}, 0, NULL, false, '2026-09-02 12:00:00'), "
        f"(7, 4, {USER_ID}, 10, NULL, true, '2026-08-01 12:00:00'), "
        f"(8, 5, {ADMIN_ID}, 300, 1, false, '2026-09-03 12:00:00'), "
        f"(9, 5, {USER_ID}, 250, NULL, false, '2026-09-03 12:00:00'), "
        f"(10, 5, {OTHER_ID}, 50, NULL, false, '2026-09-03 12:00:00'), "
        f"(11, 5, {EXPIRED_MEMBER_ID}, 0, NULL, false, '2026-09-03 12:00:00')",
        "INSERT INTO social.tournament_delete_votes (id, tournament_id, user_id, voted_at) VALUES "
        f"(1, 1, {ADMIN_ID}, '{T0}'), "
        f"(2, 2, {USER_ID}, '{T0}')",
        "SELECT setval('social.tournaments_id_seq', 100)",
        "SELECT setval('social.tournament_players_id_seq', 100)",
        "SELECT setval('social.tournament_delete_votes_id_seq', 100)",
    ]


def _template_seed_statements() -> list[str]:
    """Bot-template rows for parity/test_templates.py.

    Template 1 ('Seeded Default', default, no owner) and 4 ('Second Default')
    are visible to everyone. Template 2 ('My Template', owner user 2) has one
    junction row. Template 3 ('Other Template', owner other 4) is invisible
    to user 2 (leak/404 cases) but writable by superuser admin.
    """
    return [
        "INSERT INTO trading.bot_templates (id, user_id, name, description, strategy_type, "
        "strategy_config, product_ids, split_budget_across_pairs, is_default, created_at, "
        "updated_at) VALUES "
        f"(1, NULL, 'Seeded Default', 'seeded preset', 'indicator_based', '{{}}', '[]', "
        f"false, true, '{T0}', '{T0}'), "
        f"(2, {USER_ID}, 'My Template', 'mine', 'indicator_based', '{{\"take_profit_percentage\": 2.0}}', "
        f"'[\"BTC-USD\"]', true, false, '{T0}', '{T0}'), "
        f"(3, {OTHER_ID}, 'Other Template', 'theirs', 'grid_trading', '{{}}', '[]', "
        f"false, false, '{T0}', '{T0}'), "
        f"(4, NULL, 'Second Default', NULL, 'indicator_based', '{{}}', '[]', "
        f"false, true, '2026-09-02 12:00:00', '2026-09-02 12:00:00')",
        "INSERT INTO trading.bot_template_products (id, template_id, product_id, created_at) VALUES "
        f"(1, 2, 'BTC-USD', '{T0}')",
        "SELECT setval('trading.bot_templates_id_seq', 100)",
        "SELECT setval('trading.bot_template_products_id_seq', 100)",
    ]


def populate(url: str) -> None:
    asyncio.run(_populate(url))


def token(user_id: int, email: str = "x@parity.test", session_id: str | None = None) -> str:
    """Access token minted by the Python backend's own helper."""
    from app.auth_routers.helpers import create_access_token

    return create_access_token(user_id, email, session_id)


def raw_token(claims: dict, secret: str | None = None) -> str:
    """Arbitrary claims, signed like the backend does (or with ``secret``)."""
    from jose import jwt

    from app.config import settings

    return jwt.encode(claims, secret or settings.jwt_secret_key, algorithm="HS256")
