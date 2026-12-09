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
# System-batch PropGuard scenarios: admin-owned prop firm accounts. PROP_ACCOUNT
# has kill-switch state + equity snapshots; PROP_NOSTATE_ACCOUNT has neither
# (not-initialized + state-not-found paths); PROP_CALM_ACCOUNT has an unkilled
# state (kill-switch-not-active path).
PROP_ACCOUNT, PROP_NOSTATE_ACCOUNT, PROP_CALM_ACCOUNT = 4, 5, 6
USER_BOT, ADMIN_BOT, USER_BOT_NO_ACCOUNT = 10, 11, 12
# Bots-stats scenarios: fully populated rows (BotResponse-valid) on the admin's
# paper account, so the bots list takes the full-enrichment path offline.
# STAT_BOT is aged (created 2026-06-01) with stored running seconds and mixed
# closed positions; STAT_BOT_EMPTY has no positions (neg-zero guard).
STAT_BOT, STAT_BOT_EMPTY = 13, 14
RUNNER_BOT = 15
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
            "(7, 'admin:users', NULL), "
            # v3.60.0 demo lockdown: write permissions the guarded routes require.
            # Granted to the trader role only (same as migration
            # add_preferences_write_permission: trader yes, viewer/Observers no).
            "(8, 'preferences:write', NULL), (9, 'orders:write', NULL), (10, 'positions:write', NULL), "
            "(11, 'templates:write', NULL), (12, 'templates:delete', NULL)",
            f"INSERT INTO auth.roles (id, name, description, is_system, requires_mfa, created_at) VALUES "
            f"(1, 'trader', 'Trades', true, false, '{T0}'), (2, 'viewer', NULL, false, true, '{T0}'), "
            f"(10, 'ephemeral', NULL, false, false, '{T0}')",
            f"INSERT INTO auth.groups (id, name, description, is_system, created_at) VALUES "
            f"(1, 'Traders', 'People who trade', true, '{T0}'), (2, 'Observers', NULL, false, '{T0}'), "
            f"(10, 'Ephemeral', NULL, false, '{T0}')",
            # Trader role (user 2) also gets games:multiplayer + admin:users so
            # game-history/donations-admin happy paths and the viewer role
            # (user 4: bots:read + games:play only) exercise the 403 branch.
            # Inserted out of id order on purpose: physical order differs from
            # id order, so any unordered nested-collection read diverges.
            "INSERT INTO auth.role_permissions (role_id, permission_id) VALUES "
            "(1,7),(1,5),(1,3),(1,2),(1,6),(1,1),(2,4),(2,1),"
            "(1,8),(1,9),(1,10),(1,11),(1,12)",
            "INSERT INTO auth.group_roles (group_id, role_id) VALUES (1,1),(2,2)",
            f"INSERT INTO auth.user_groups (user_id, group_id) VALUES ({USER_ID},1),({USER_ID},2),({OTHER_ID},2)",
            f"INSERT INTO auth.revoked_tokens (jti, user_id, revoked_at, expires_at) VALUES "
            f"('{REVOKED_JTI}', {USER_ID}, '{T0}', '{FAR_FUTURE}')",
            f"INSERT INTO auth.active_sessions (user_id, session_id, created_at, expires_at, is_active) VALUES "
            f"({USER_ID}, '{SESSION_OK}', '{T0}', '{FAR_FUTURE}', true), "
            f"({USER_ID}, '{SESSION_EXPIRED}', '{T0}', '{PAST}', true), "
            f"({USER_ID}, '{SESSION_ENDED}', '{T0}', '{FAR_FUTURE}', false)",
            # Admin parity: user 4 holds two active sessions with distinct
            # timestamps (ordering proof) and NULL IPs (no geo lookup — the
            # parity sandbox blocks Python's network but not the Rust side's,
            # so any real IP would diverge).
            "INSERT INTO auth.active_sessions (id, user_id, session_id, ip_address, user_agent, "
            "created_at, expires_at, is_active) VALUES "
            f"(10, {OTHER_ID}, '00000000-0000-4000-8000-000000000010', NULL, 'ParityAgent/1.0', "
            f"'2026-09-02 10:00:00', '{FAR_FUTURE}', true), "
            f"(11, {OTHER_ID}, '00000000-0000-4000-8000-000000000011', NULL, NULL, "
            f"'2026-09-03 10:00:00', '{FAR_FUTURE}', true)",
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
            f"({INACTIVE_ACCOUNT}, {USER_ID}, 'Old DEX', 'dex', false, false, NULL, '{T0}', '{T0}', false), "
            f"({PROP_ACCOUNT}, {ADMIN_ID}, 'Admin Prop', 'cex', false, true, 'coinbase', "
            f"'{T0}', '{T0}', false), "
            f"({PROP_NOSTATE_ACCOUNT}, {ADMIN_ID}, 'Admin Prop 2', 'cex', false, true, 'coinbase', "
            f"'{T0}', '{T0}', false), "
            f"({PROP_CALM_ACCOUNT}, {ADMIN_ID}, 'Admin Prop 3', 'cex', false, true, 'coinbase', "
            f"'{T0}', '{T0}', false)",
            f"UPDATE trading.accounts SET prop_firm = 'hyrotrader', prop_daily_drawdown_pct = 5.0, "
            f"prop_total_drawdown_pct = 10.0, prop_initial_deposit = 100000 "
            f"WHERE id IN ({PROP_ACCOUNT}, {PROP_NOSTATE_ACCOUNT}, {PROP_CALM_ACCOUNT})",
            # PropGuard state for PROP_ACCOUNT (live kill switch + drawdown math)
            # and PROP_CALM_ACCOUNT (unkilled: kill-switch-not-active path).
            "INSERT INTO reporting.prop_firm_state (id, account_id, initial_deposit, "
            "daily_start_equity, daily_start_timestamp, current_equity, "
            "current_equity_timestamp, is_killed, kill_reason, daily_pnl, total_pnl, "
            "created_at, updated_at) VALUES "
            f"(1, {PROP_ACCOUNT}, 100000, 99000, '2026-09-02 10:00:00', 98000, "
            f"'2026-09-02 12:00:00', true, 'test kill', -1000, -2000, '{T0}', '{T0}'), "
            f"(2, {PROP_CALM_ACCOUNT}, 50000, 50000, '2026-09-02 10:00:00', 51000, "
            f"'2026-09-02 12:00:00', false, NULL, 1000, 1000, '{T0}', '{T0}')",
            "SELECT setval('reporting.prop_firm_state_id_seq', 100)",
            # Equity snapshots for PROP_ACCOUNT (history charting).
            "INSERT INTO reporting.prop_firm_equity_snapshots (id, account_id, equity, "
            "daily_drawdown_pct, total_drawdown_pct, daily_pnl, is_killed, \"timestamp\") VALUES "
            f"(1, {PROP_ACCOUNT}, 98500, 0.51, 1.5, -500, false, '2026-09-02 10:00:00'), "
            f"(2, {PROP_ACCOUNT}, 98000, 1.01, 2.0, -1000, true, '2026-09-02 12:00:00')",
            "SELECT setval('reporting.prop_firm_equity_snapshots_id_seq', 100)",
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
            f"'SOL-USD', '[\"SOL-USD\"]', false, '{T0}', '{T0}'), "
            # Social-batch webhook scenarios: bulk's Runner is flagged active
            # (inert data — no trader runs in parity) so /start-already-running
            # and /stop-running have a target; account NULL so deactivation
            # skips exchange resolution exactly like Python with no client.
            f"({RUNNER_BOT}, {BULK_REVOKED_ID}, 'Runner', NULL, 'cex', 'indicator_based', '{{}}', "
            f"'ETH-USD', '[\"ETH-USD\"]', true, '{T0}', '{T0}')",
            # Telegram settings for social-batch webhook/settings scenarios.
            # Fixed secrets/chats so webhook lookups are deterministic.
            "INSERT INTO system.telegram_settings (id, user_id, bot_token, chat_id, "
            f"notify_order_filled, notify_position_opened, notify_position_closed, "
            f"notify_bot_started, notify_bot_stopped, commands_enabled, webhook_secret, "
            f"created_at, updated_at) VALUES "
            f"(1, {ADMIN_ID}, 'admintoken', '111', true, true, true, true, true, true, "
            f"'parity-secret-admin', '{T0}', '{T0}'), "
            f"(2, {USER_ID}, 'usertoken', '222', true, true, true, true, true, true, "
            f"'parity-secret-user', '{T0}', '{T0}'), "
            f"(3, {BULK_REVOKED_ID}, 'bulktoken', '555', true, true, true, true, true, true, "
            f"'parity-secret-bulk', '{T0}', '{T0}')",
            "SELECT setval('system.telegram_settings_id_seq', 100)",
            # Backfill ADMIN_BOT's and USER_BOT's non-nullable BotResponse
            # columns so bot-validating routes return 200 (both backends
            # validate the same row; without this both sides 500 identically
            # and assert_same passes vacuously — see T-rust-rebalancer-dynamic-max).
            f"UPDATE trading.bots SET market_type = 'spot', split_budget_across_pairs = false, "
            f"reserved_btc_balance = 0.0, reserved_usd_balance = 0.0, budget_percentage = 0.0, "
            f"check_interval_seconds = 300, bot_rebalancer_enabled = false, "
            f"bot_rebalancer_target_pct = 0.0 WHERE id IN ({ADMIN_BOT}, {USER_BOT})",
            # Dynamic-max-enabled USD group for USER_ACCOUNT: the GET port must
            # surface stored dynamic_max_* columns (T-rust-rebalancer-dynamic-max
            # — prod showed the toggle snapping off because the Rust GET omitted
            # them). Values mirror a live prod row (ceiling 120, floor 50).
            # Link-group columns (migrations 115 + 116): schema.sql is a
            # prod dump that predates them, so add idempotently here.
            # (Same precedent as the migration 110 columns below.)
            "ALTER TABLE reporting.report_goals "
            "ADD COLUMN IF NOT EXISTS link_group_id character varying(64)",
            "ALTER TABLE reporting.expense_items "
            "ADD COLUMN IF NOT EXISTS link_group_id character varying(64)",
            "ALTER TABLE reporting.report_schedules "
            "ADD COLUMN IF NOT EXISTS link_group_id character varying(64)",
            "ALTER TABLE trading.bots "
            "ADD COLUMN IF NOT EXISTS link_group_id character varying(64)",
            # Migration 110 columns (persisted pass status): schema.sql is a
            # prod dump that predates them, so add idempotently here.
            "ALTER TABLE trading.bot_rebalancer_groups "
            "ADD COLUMN IF NOT EXISTS dm_effective_max_pct double precision",
            "ALTER TABLE trading.bot_rebalancer_groups "
            "ADD COLUMN IF NOT EXISTS dm_stress double precision",
            "ALTER TABLE trading.bot_rebalancer_groups "
            "ADD COLUMN IF NOT EXISTS dm_calm_streak integer",
            "ALTER TABLE trading.bot_rebalancer_groups "
            "ADD COLUMN IF NOT EXISTS dm_state character varying(10)",
            "ALTER TABLE trading.bot_rebalancer_groups "
            "ADD COLUMN IF NOT EXISTS dm_computed_at timestamp without time zone",
            f"INSERT INTO trading.bot_rebalancer_groups (account_id, base_currency, max_total_pct, "
            f"overweight_tolerance_pct, enabled, adaptive_enabled, adaptive_intensity, "
            f"max_floor_pct, dynamic_max_enabled, dynamic_max_suggest_only) VALUES "
            f"({USER_ACCOUNT}, 'USD', 120.0, 5.0, true, false, 'medium', 50.0, true, true)",
            # A computed pass stamped this status: both GETs must serve these
            # stored values instead of cold defaults (effective=ceiling,
            # stress 0, streak 0, holding).
            f"UPDATE trading.bot_rebalancer_groups SET dm_effective_max_pct = 95.5, "
            f"dm_stress = 0.25, dm_calm_streak = 2, dm_state = 'tightening', "
            f"dm_computed_at = '{T0}' "
            f"WHERE account_id = {USER_ACCOUNT} AND base_currency = 'USD'",
            "SELECT setval('trading.bot_rebalancer_groups_id_seq', 100)",
            # Fully populated stats-scenario bots (distinct created_at values
            # keep ORDER BY created_at DESC total; never start dev bots).
            "INSERT INTO trading.bots (id, user_id, name, account_id, exchange_type, market_type, "
            "strategy_type, strategy_config, product_id, product_ids, split_budget_across_pairs, "
            "is_active, check_interval_seconds, reserved_btc_balance, reserved_usd_balance, "
            "budget_percentage, created_at, updated_at, total_running_seconds, last_started_at, "
            "bot_rebalancer_enabled, bot_rebalancer_target_pct) VALUES "
            f"({STAT_BOT}, {ADMIN_ID}, 'Parity Stats', {ADMIN_ACCOUNT}, 'cex', 'spot', "
            f"'indicator_based', '{{\"max_concurrent_deals\": 2}}', 'ETH-USD', "
            f"'[\"ETH-USD\", \"SOL-USD\"]', false, false, 300, 0.0, 1000.0, 0.0, "
            f"'2026-06-01 12:00:00', '2026-06-01 12:00:00', 259200.0, NULL, false, 0.0), "
            f"({STAT_BOT_EMPTY}, {ADMIN_ID}, 'Parity Empty', {ADMIN_ACCOUNT}, 'cex', 'spot', "
            f"'grid', '{{}}', 'BTC-USD', '[\"BTC-USD\"]', false, false, 300, 0.0, 0.0, 0.0, "
            f"'2026-09-02 12:00:00', '2026-09-02 12:00:00', 0.0, NULL, false, 0.0)",
            "INSERT INTO trading.bot_products (id, bot_id, product_id, created_at) VALUES "
            f"(1, {STAT_BOT}, 'ETH-USD', '{T0}'), "
            f"(2, {STAT_BOT}, 'SOL-USD', '{T0}'), "
            f"(3, {STAT_BOT_EMPTY}, 'BTC-USD', '{T0}')",
            "SELECT setval('trading.bot_products_id_seq', 100)",
            # Mixed closed positions for STAT_BOT: a winner, a loser, and a
            # manual-close winner (excluded from win-rate numerator+denominator),
            # plus one open position. Stored BTC prices keep conversion exact.
            "INSERT INTO trading.positions (id, bot_id, account_id, user_id, user_attempt_number, "
            "user_deal_number, product_id, status, opened_at, closed_at, direction, exchange_type, "
            "strategy_config_snapshot, initial_quote_balance, max_quote_allowed, total_quote_spent, "
            "total_base_acquired, average_buy_price, sell_price, total_quote_received, profit_quote, "
            "profit_percentage, btc_usd_price_at_open, btc_usd_price_at_close, profit_usd, "
            "last_error_message, last_error_timestamp, notes, closing_via_limit, limit_close_order_id, "
            "exit_reason, entry_fees_quote, exit_fees_quote, exit_source, execution_override, safety_order_plan) "
            "VALUES "
            f"(201, {STAT_BOT}, {ADMIN_ACCOUNT}, {ADMIN_ID}, 1, 1, 'SOL-USD', 'closed', "
            f"'2026-08-01 10:00:00', '2026-08-05 12:00:00', 'long', 'cex', '{{}}', 100.0, 100.0, 100.0, "
            f"0.5, 200.0, 210.0, 105.0, 5.0, 5.0, 60000.0, 61000.0, 5.0, NULL, NULL, NULL, false, NULL, "
            f"'take_profit', 0.1, 0.1, 'engine', NULL, NULL), "
            f"(202, {STAT_BOT}, {ADMIN_ACCOUNT}, {ADMIN_ID}, 2, 2, 'ETH-USD', 'closed', "
            f"'2026-08-10 10:00:00', '2026-08-12 12:00:00', 'long', 'cex', '{{}}', 50.0, 50.0, 50.0, "
            f"0.02, 2500.0, 2400.0, 48.0, -2.0, -4.0, 60500.0, 60800.0, -2.0, NULL, NULL, NULL, false, NULL, "
            f"'stop_loss', 0.05, 0.05, 'engine', NULL, NULL), "
            f"(203, {STAT_BOT}, {ADMIN_ACCOUNT}, {ADMIN_ID}, 3, 3, 'ETH-USD', 'closed', "
            f"'2026-08-15 10:00:00', '2026-08-16 12:00:00', 'long', 'cex', '{{}}', 20.0, 20.0, 20.0, "
            f"0.008, 2500.0, 3750.0, 30.0, 10.0, 50.0, 60000.0, 60000.0, 10.0, NULL, NULL, NULL, false, NULL, "
            f"'manual', 0.02, 0.02, 'engine', NULL, NULL), "
            f"(204, {STAT_BOT}, {ADMIN_ACCOUNT}, {ADMIN_ID}, 4, 4, 'ETH-USD', 'open', "
            f"'2026-09-01 10:00:00', NULL, 'long', 'cex', '{{}}', 30.0, 30.0, 30.0, "
            f"0.012, 2500.0, NULL, NULL, NULL, NULL, 60000.0, NULL, NULL, NULL, NULL, NULL, false, NULL, "
            f"NULL, 0.0, 0.0, NULL, NULL, NULL)",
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
            # Signals: user (positions 101/102/104, account 1), admin-only
            # (105, account 2), and a NULL-position orphan visible to nobody.
            # Mixed microseconds, NULL action/reason, and zero floats.
            "INSERT INTO trading.signals (id, position_id, \"timestamp\", signal_type, macd_value, "
            "macd_signal, macd_histogram, price, action_taken, reason) VALUES "
            "(1, 101, '2026-09-01 10:00:00', 'macd_bullish', 1.5, 1.2, 0.3, 2500.0, 'buy', 'fresh cross'), "
            "(2, 101, '2026-09-01 11:30:00.123456', 'macd_bearish', -0.5, -0.2, -0.3, 2450.0, NULL, NULL), "
            "(3, 102, '2026-09-02 10:00:00', 'macd_bullish', 2.0, 1.8, 0.2, 66000.0, 'hold', NULL), "
            "(4, 105, '2026-09-01 09:00:00', 'macd_bullish', 5.0, 4.5, 0.5, 62000.0, 'buy', 'admin signal'), "
            "(5, 104, '2026-09-03 10:00:00', 'rsi_oversold', 0.0, 0.0, 0.0, 0.15, NULL, 'botless'), "
            "(6, NULL, '2026-09-03 11:00:00', 'macd_bullish', 1.0, 1.0, 0.0, 1.0, NULL, 'orphan')",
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
            # Minimum-mode exit conditions currently met (drives the UI TP glow).
            "UPDATE trading.positions SET tp_condition_armed = true WHERE id = 101",
            # Exit-progress fixtures (T-rust-batch-a2): 108 has partial_sell
            # chunks plus a live ladder generation; 109 has only an abandoned
            # (all-cancelled) ladder and stays omitted. Ids 10+ are free
            # (sequences restart at 1000 below).
            "INSERT INTO trading.positions (id, bot_id, account_id, user_id, user_attempt_number, "
            "user_deal_number, product_id, status, opened_at, closed_at, direction, exchange_type, "
            "strategy_config_snapshot, initial_quote_balance, max_quote_allowed, total_quote_spent, "
            "total_base_acquired, average_buy_price, sell_price, total_quote_received, profit_quote, "
            "profit_percentage, btc_usd_price_at_open, btc_usd_price_at_close, profit_usd, "
            "last_error_message, last_error_timestamp, notes, closing_via_limit, limit_close_order_id, "
            "exit_reason, entry_fees_quote, exit_fees_quote, exit_source, execution_override, safety_order_plan) "
            "VALUES "
            f"(108, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 5, NULL, 'NEAR-USD', 'open', "
            "'2026-09-04 10:00:00', NULL, 'long', 'cex', '{}', 100.0, 100.0, 60.0, 2.0, 30.0, NULL, NULL, "
            "NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, false, NULL, NULL, 0.0, 0.0, NULL, NULL, NULL), "
            f"(109, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 6, NULL, 'APT-USD', 'open', "
            "'2026-09-04 11:00:00', NULL, 'long', 'cex', '{}', 50.0, 50.0, 50.0, 1.0, 25.0, NULL, NULL, "
            "NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, false, NULL, NULL, 0.0, 0.0, NULL, NULL, NULL)",
            "INSERT INTO trading.trades (id, position_id, timestamp, side, quote_amount, base_amount, price, "
            "trade_type, order_id, dca_levels, fee_quote) VALUES "
            "(10, 108, '2026-09-04 10:00:00', 'buy', 60.0, 2.0, 30.0, 'initial', 'o10', 1, 0.1), "
            "(11, 108, '2026-09-04 12:00:00', 'sell', 16.5, 0.5, 33.0, 'partial_sell', 'o11', 1, 0.02), "
            "(12, 108, '2026-09-04 13:00:00', 'sell', 17.0, 0.5, 34.0, 'partial_sell', 'o12', 1, 0.02)",
            "INSERT INTO trading.pending_orders (id, position_id, bot_id, order_id, product_id, side, order_type, "
            "limit_price, quote_amount, base_amount, trade_type, status, created_at, filled_base_amount, "
            "remaining_base_amount, reserved_amount_quote, reserved_amount_base, time_in_force, is_manual, "
            "is_post_only) VALUES "
            f"(10, 108, {USER_BOT}, 'LAD-1', 'NEAR-USD', 'SELL', 'limit', 35.0, 35.0, 1.0, 'ladder_step_1', "
            f"'pending', '{T0}', 0.0, 1.0, 0.0, 0.0, 'GTC', false, false), "
            f"(11, 108, {USER_BOT}, 'LAD-2', 'NEAR-USD', 'SELL', 'limit', 36.0, 36.0, 1.0, 'ladder_step_2', "
            f"'pending', '{T0}', 0.0, 1.0, 0.0, 0.0, 'GTC', false, false), "
            f"(12, 109, {USER_BOT}, 'LAD-3', 'APT-USD', 'SELL', 'limit', 27.0, 27.0, 1.0, 'ladder_step_1', "
            f"'cancelled', '{T0}', 0.0, 1.0, 0.0, 0.0, 'GTC', false, false), "
            f"(13, 109, {USER_BOT}, 'LAD-4', 'APT-USD', 'SELL', 'limit', 28.0, 28.0, 1.0, 'ladder_step_2', "
            f"'cancelled', '{T0}', 0.0, 1.0, 0.0, 0.0, 'GTC', false, false)",
            # Soft-block by_pair fixtures (account 1, enabled N=2): in-window
            # closes with a tie (BTC/SOL at -5.0), a NULL-profit close (XRP ->
            # 0.0), rounding cases (ETH/DOGE), and a stale close (AVAX, 40d,
            # outside the 30d window) that must stay absent. Timestamps are
            # relative to real now, like the realized-pnl 30d window itself.
            f"INSERT INTO trading.soft_block_config (account_id, enabled, n, updated_at) VALUES "
            f"({USER_ACCOUNT}, true, 2, '{(now).replace(microsecond=0)}')",
            "INSERT INTO trading.positions (id, bot_id, account_id, user_id, product_id, status, opened_at, "
            "closed_at, direction, exchange_type, profit_usd, initial_quote_balance, max_quote_allowed, "
            "total_quote_spent, total_base_acquired, average_buy_price, closing_via_limit) VALUES "
            f"(901, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 'ETH-USD', 'closed', "
            f"'{(now - timedelta(days=6)).replace(microsecond=0)}', "
            f"'{(now - timedelta(days=5)).replace(microsecond=0)}', 'long', 'cex', -50.126, "
            f"50.0, 50.0, 50.0, 0.3, 166.0, false), "
            f"(902, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 'BTC-USD', 'closed', "
            f"'{(now - timedelta(days=5)).replace(microsecond=0)}', "
            f"'{(now - timedelta(days=4)).replace(microsecond=0)}', 'long', 'cex', -5.0, "
            f"50.0, 50.0, 50.0, 0.001, 50000.0, false), "
            f"(903, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 'SOL-USD', 'closed', "
            f"'{(now - timedelta(days=4)).replace(microsecond=0)}', "
            f"'{(now - timedelta(days=3)).replace(microsecond=0)}', 'long', 'cex', -5.0, "
            f"50.0, 50.0, 50.0, 0.3, 166.0, false), "
            f"(904, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 'XRP-USD', 'closed', "
            f"'{(now - timedelta(days=3)).replace(microsecond=0)}', "
            f"'{(now - timedelta(days=2)).replace(microsecond=0)}', 'long', 'cex', NULL, "
            f"50.0, 50.0, 50.0, 100.0, 0.5, false), "
            f"(905, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 'DOGE-USD', 'closed', "
            f"'{(now - timedelta(days=2)).replace(microsecond=0)}', "
            f"'{(now - timedelta(days=1)).replace(microsecond=0)}', 'long', 'cex', 20.456, "
            f"50.0, 50.0, 50.0, 300.0, 0.15, false), "
            f"(906, {USER_BOT}, {USER_ACCOUNT}, {USER_ID}, 'AVAX-USD', 'closed', "
            f"'{(now - timedelta(days=41)).replace(microsecond=0)}', "
            f"'{(now - timedelta(days=40)).replace(microsecond=0)}', 'long', 'cex', -999.0, "
            f"50.0, 50.0, 50.0, 2.0, 25.0, false)",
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
            # Report goals: user 2 owns a balance goal, an expenses goal
            # (with items below), and an income goal (trend 400 case); admin
            # owns a profit goal (scoping cases).
            "INSERT INTO reporting.report_goals (id, user_id, account_id, name, target_type, "
            "target_currency, target_value, target_balance_value, target_profit_value, "
            "income_period, time_horizon_months, start_date, target_date, is_active, "
            "achieved_at, created_at, updated_at, expense_period, tax_withholding_pct, "
            "expense_sort_mode, chart_horizon, show_minimap, minimap_threshold_days) VALUES "
            f"(1, {USER_ID}, {USER_ACCOUNT}, 'Reach 50k', 'balance', 'USD', 50000, NULL, NULL, "
            f"NULL, 12, '{T0}', '2027-09-01 12:00:00', true, NULL, '{T0}', '{T0}', NULL, 0, "
            "'amount_asc', 'auto', true, 90), "
            f"(2, {USER_ID}, {USER_ACCOUNT}, 'Monthly budget', 'expenses', 'USD', 2100, NULL, "
            f"NULL, NULL, 12, '{T0}', '2027-09-01 12:00:00', true, NULL, '{T0}', '{T0}', "
            "'monthly', 10, 'custom', 'auto', true, 90), "
            f"(3, {ADMIN_ID}, {ADMIN_ACCOUNT}, 'Admin profit', 'profit', 'USD', 10000, NULL, "
            f"NULL, NULL, 6, '{T0}', '2027-03-01 12:00:00', true, NULL, '{T0}', '{T0}', NULL, 0, "
            "'amount_asc', 'auto', true, 90), "
            f"(4, {USER_ID}, {USER_ACCOUNT}, 'Side income', 'income', 'USD', 2000, NULL, NULL, "
            f"'monthly', 12, '{T0}', '2027-09-01 12:00:00', true, NULL, '{T0}', '{T0}', NULL, 0, "
            "'amount_asc', 'auto', true, 90), "
            f"(5, {ADMIN_ID}, {ADMIN_ACCOUNT}, 'Admin budget', 'expenses', 'USD', 150, NULL, "
            f"NULL, NULL, 12, '{T0}', '2027-09-01 12:00:00', true, NULL, '{T0}', '{T0}', "
            "'monthly', 0, 'amount_asc', 'auto', true, 90)",
            "SELECT setval('reporting.report_goals_id_seq', 100)",
            # Expense items for goal 2 (two fixed expenses + one savings
            # target; distinct created_at for deterministic ordering).
            "INSERT INTO reporting.expense_items (id, goal_id, user_id, category, name, amount, "
            "frequency, frequency_n, frequency_anchor, due_day, due_month, login_url, "
            "amount_mode, percent_of_income, percent_basis, is_active, sort_order, created_at, "
            "updated_at, item_type, savings_target_amount, savings_target_date, "
            "savings_is_recurring, savings_recurrence_months, assumed_growth_rate_pct, "
            "savings_current_balance) VALUES "
            f"(1, 2, {USER_ID}, 'Housing', 'Rent', 1500, 'monthly', NULL, NULL, 1, NULL, NULL, "
            f"'fixed', NULL, NULL, true, 0, '{T0}', '{T0}', 'expense', NULL, NULL, false, "
            "NULL, NULL, 0), "
            f"(2, 2, {USER_ID}, 'Food', 'Groceries', 600, 'monthly', NULL, NULL, NULL, NULL, "
            f"NULL, 'fixed', NULL, NULL, true, 1, '2026-09-01 13:00:00', '{T0}', 'expense', "
            "NULL, NULL, false, NULL, NULL, 0), "
            f"(3, 2, {USER_ID}, 'Savings', 'Emergency fund', 0, 'monthly', NULL, NULL, NULL, "
            f"NULL, NULL, 'fixed', NULL, NULL, true, 2, '2026-09-01 14:00:00', '{T0}', "
            "'savings_target', 10000, '2027-09-01', false, NULL, 5.0, 2000), "
            f"(4, 5, {ADMIN_ID}, 'Subscriptions', 'Software', 100, 'monthly', NULL, NULL, NULL, "
            f"NULL, NULL, 'fixed', NULL, NULL, true, 0, '{T0}', '{T0}', 'expense', NULL, NULL, "
            "false, NULL, NULL, 0), "
            f"(5, 5, {ADMIN_ID}, 'Subscriptions', 'Domains', 50, 'yearly', NULL, NULL, NULL, "
            f"NULL, NULL, 'fixed', NULL, NULL, true, 1, '2026-09-01 13:00:00', '{T0}', "
            "'expense', NULL, NULL, false, NULL, NULL, 0)",
            "SELECT setval('reporting.expense_items_id_seq', 100)",
            # Report schedules: user 2 weekly on account 1 (linked to goal 1);
            # admin monthly on account 2 (scoping cases).
            "INSERT INTO reporting.report_schedules (id, user_id, account_id, name, periodicity, "
            "schedule_type, schedule_days, quarter_start_month, period_window, lookback_value, "
            "lookback_unit, force_standard_days, show_expense_lookahead, is_enabled, "
            "recipients, ai_provider, generate_ai_summary, last_run_at, next_run_at, "
            "created_at, updated_at, chart_horizon, chart_lookahead_multiplier, show_minimap, "
            "retention_count, retention_days) VALUES "
            f"(1, {USER_ID}, {USER_ACCOUNT}, 'Weekly report', 'Every Mon - full prior period', "
            f"'weekly', '[0]', NULL, 'full_prior', NULL, NULL, NULL, true, true, "
            "'[{\"email\": \"user@parity.test\", \"color_scheme\": \"dark\"}]', NULL, true, NULL, "
            f"'2026-09-08 06:00:00', '{T0}', '{T0}', 'auto', 1.0, true, NULL, NULL), "
            f"(2, {ADMIN_ID}, {ADMIN_ACCOUNT}, 'Admin monthly', "
            f"'Monthly on 1st - full prior period', 'monthly', '[1]', NULL, 'full_prior', NULL, "
            f"NULL, NULL, true, true, '[]', 'openai', false, NULL, '2026-10-01 06:00:00', "
            f"'{T0}', '{T0}', 'auto', 1.0, true, NULL, NULL)",
            "SELECT setval('reporting.report_schedules_id_seq', 100)",
            "INSERT INTO reporting.report_schedule_goals (schedule_id, goal_id) VALUES "
            "(1, 1), (2, 3)",
            "SELECT setval('reporting.report_schedule_goals_id_seq', 100)",
            # Reports: user 2 owns two on schedule 1 (one with fixed PDF bytes
            # for the byte-for-byte download check, one without a PDF) plus a
            # stale pending row (generate must reap it); admin owns one.
            "INSERT INTO reporting.reports (id, user_id, account_id, schedule_id, period_start, "
            "period_end, periodicity, report_data, html_content, pdf_content, ai_summary, "
            "ai_provider_used, delivery_status, delivered_at, delivery_recipients, "
            "delivery_error, generation_status, generation_error, created_at) VALUES "
            f"(1, {USER_ID}, {USER_ACCOUNT}, 1, '2026-08-25 00:00:00', '2026-09-01 00:00:00', "
            f"'Every Mon - full prior period', '{{\"account_value_usd\": 10000}}', "
            "'<h1>Weekly</h1>', decode('255044462d706172697479', 'hex'), NULL, NULL, "
            f"'manual', NULL, NULL, NULL, 'complete', NULL, '{T0}'), "
            f"(2, {USER_ID}, {USER_ACCOUNT}, 1, '2026-08-25 00:00:00', '2026-09-01 00:00:00', "
            f"'Every Mon - full prior period', NULL, '<h1>No pdf</h1>', NULL, NULL, NULL, "
            "'manual', NULL, NULL, NULL, 'complete', NULL, '2026-09-01 13:00:00'), "
            f"(3, {ADMIN_ID}, {ADMIN_ACCOUNT}, 2, '2026-08-01 00:00:00', '2026-09-01 00:00:00', "
            f"'Monthly on 1st - full prior period', NULL, NULL, NULL, NULL, NULL, 'manual', "
            f"NULL, NULL, NULL, 'complete', NULL, '{T0}'), "
            f"(99, {USER_ID}, {USER_ACCOUNT}, 1, '2026-08-25 00:00:00', '2026-09-01 00:00:00', "
            f"'Every Mon - full prior period', NULL, NULL, NULL, NULL, NULL, 'pending', NULL, "
            "NULL, NULL, 'pending', NULL, '2020-01-01 00:00:00')",
            "SELECT setval('reporting.reports_id_seq', 100)",
            # Goal snapshots for goal 1 (trend reads, no backfill needed).
            "INSERT INTO reporting.goal_progress_snapshots (id, goal_id, user_id, snapshot_date, "
            "current_value, target_value, progress_pct, on_track, created_at) VALUES "
            f"(1, 1, {USER_ID}, '2026-09-01 00:00:00', 40000, 50000, 80, true, '{T0}'), "
            f"(2, 1, {USER_ID}, '2026-09-02 00:00:00', 41000, 50000, 82, true, '{T0}')",
            "SELECT setval('reporting.goal_progress_snapshots_id_seq', 100)",
            # Account value snapshots (trading metrics + trend backfill).
            "INSERT INTO reporting.account_value_snapshots (id, account_id, user_id, "
            "snapshot_date, total_value_btc, total_value_usd, created_at) VALUES "
            f"(1, {USER_ACCOUNT}, {USER_ID}, '2026-09-01 00:00:00', 0.5, 40000, '{T0}'), "
            f"(2, {USER_ACCOUNT}, {USER_ID}, '2026-09-02 00:00:00', 0.51, 41000, '{T0}')",
            "SELECT setval('reporting.account_value_snapshots_id_seq', 100)",
            # Transfers for system-batch scenarios: one deposit + one withdrawal
            # on the user's account (nonzero list/summary/delete paths).
            "INSERT INTO reporting.account_transfers (id, user_id, account_id, transfer_type, "
            "amount, currency, amount_usd, occurred_at, source, created_at) VALUES "
            f"(1, {USER_ID}, {USER_ACCOUNT}, 'deposit', 100.0, 'USD', 100.0, "
            f"'2026-09-01 12:00:00', 'manual', '{T0}'), "
            f"(2, {USER_ID}, {USER_ACCOUNT}, 'withdrawal', 50.0, 'USD', 50.0, "
            f"'2026-09-02 12:00:00', 'manual', '{T0}')",
            "SELECT setval('reporting.account_transfers_id_seq', 100)",
            # AI provider credential: user 2 has claude configured.
            "INSERT INTO content.ai_provider_credentials (id, user_id, provider, api_key, "
            "is_active, created_at, updated_at, last_used_at) VALUES "
            f"(1, {USER_ID}, 'claude', 'parity-key', true, '{T0}', '{T0}', NULL)",
            "SELECT setval('content.ai_provider_credentials_id_seq', 100)",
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


SEED_TOKEN_MINUTES = 24 * 60


def token(user_id: int, email: str = "x@parity.test", session_id: str | None = None) -> str:
    """Access token minted by the Python backend's own helper.

    Long-lived on purpose: some modules mint tokens at collection time and a
    full run under load outlasts the 30-minute production lifetime.
    """
    from unittest.mock import patch

    from app.auth_routers.helpers import create_access_token
    from app.config import settings

    with patch.object(settings, "jwt_access_token_expire_minutes", SEED_TOKEN_MINUTES):
        return create_access_token(user_id, email, session_id)


def raw_token(claims: dict, secret: str | None = None) -> str:
    """Arbitrary claims, signed like the backend does (or with ``secret``)."""
    import jwt

    from app.config import settings

    return jwt.encode(claims, secret or settings.jwt_secret_key, algorithm="HS256")
