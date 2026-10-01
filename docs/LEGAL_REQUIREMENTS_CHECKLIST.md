# Legal Requirements Checklist

> Research brief, 2026-10-01. NOT legal advice — checklist for a later attorney conversation only.

**I am NOT a lawyer. This is NOT legal advice — checklist for a later attorney conversation only.**

Read-only review of shared checkout on `main` (no edits, runs, or deploys).

# Legal-requirements checklist — ZenithGrid (self-custody bot trading own Coinbase keys; paper mode for others)

## 1. Disclosures (before live trading / connecting real funds)

- **General trading + automation risk warning.** Plausible source: SEC/CFTC anti-fraud + state UDAP; exchange ToS requires informed user. Product: gate live-account creation and bot-start behind scroll-to-accept warning (loss of all funds, bugs, outages, backtest≠live, slippage). Evidence HELPS: [RiskDisclaimer.tsx](frontend/src/components/shared/RiskDisclaimer.tsx:48), [Login.tsx EULA §§5–6](<frontend/src/pages/Login.tsx:861>) (bugs, rapid auto-losses, no profit guarantee). Gap: confirm disclaimer also fires immediately before connecting a *live* key, not just signup/dashboard.
- **Not investment advice / no advisor status.** Plausible source: Investment Advisers Act; saying "AI decided" can look like advice. Product: "tool only, not financial/legal/tax advice, not a registered advisor" on signup, bot pages, AI-opinion surfaces. Evidence HELPS: [Login.tsx §7](<frontend/src/pages/Login.tsx:876>), [RiskDisclaimer.tsx](<frontend/src/components/shared/RiskDisclaimer.tsx:83>). Gap: AI opinion/signal cards need same label inline.
- **Self-only trigger:** above two already needed even for single operator. **Friends/family+:** add re-acceptance on version change (`terms_accepted_at` exists — [auth.py](backend/app/models/auth.py:78), migration `add_user_terms_accepted.py`); store version accepted, not just timestamp (gap).

## 2. Customer protections (custody, withdrawals, loss liability)

- **Non-custodial posture: user keys, exchange holds funds.** Plausible source: SEC/CFTC custody rules + state money-transmitter law (avoid holding funds). Product: never take deposits; user pastes own keys; withdrawals happen on exchange, not in app. Evidence HELPS: [AddAccountModal.tsx](frontend/src/components/account/AddAccountModal.tsx:97) (own CEX keys), [COMMERCIALIZATION.md](<COMMERCIALIZATION.md:1>) (per-user keys). Gap: no explicit "we never hold or move your funds except placing orders via your keys" sentence in EULA.
- **Least-privilege API keys (no withdraw permission).** Plausible source: exchange ToS + negligence duty. Product: instruct/restrict to trade-only keys; warn if withdraw-enabled key connected. Gap: `AddAccountModal` collects key/secret with no withdraw-permission warning or check found; Coinbase `transfer_sync`/`transaction_api` read transfers only.
- **Key storage + loss liability.** Plausible source: FTC/state reasonable-safeguards duty. Product: encrypted at rest, masked in UI, clear "you guard credentials; losses yours." Evidence HELPS: [encryption.py](backend/app/encryption.py:1) (Fernet, rotation, `mask_api_key`), EULA §§4/8–12. Gap: no documented rotation/breach-rotation flow.
- **Trigger:** self-only = good hygiene; outside-capital/SaaS = mandatory, plus auditor review (already listed as unchecked in COMMERCIALIZATION Phase 4).

## 3. Transparency (performance, backtests, fees)

- **No hypothetical-performance deception.** Plausible source: SEC Marketing Rule / CFTC + FTC truth-in-advertising. Product: every backtest labeled simulated with fees/assumptions; never mix paper P&L with live. Evidence HELPS: [StrategyPreview.tsx](<frontend/src/components/bots/StrategyPreview.tsx:105>) ("Past performance does not guarantee…", fee%+lookback shown); [App.tsx](<frontend/src/App.tsx:438>) paper banner; `PaperTradingToggle`/`PaperTradingManager` separation. Gap: `COMMERCIALIZATION.md` Phase 4 plans "testimonials/track record" — lawyer must pre-approve any published numbers (net-of-fees, live vs backtest labeling, consent for testimonials).
- **Fee disclosure.** Plausible source: FTC/state UDAP; SaaS billing rules (Stripe later). Product: show exchange maker/taker tier where decisions depend on it + own subscription price (when exists). Evidence HELPS: [fee_summary_service.py](backend/app/services/fee_summary_service.py:1), fee-tier row in `AccountsManagement.tsx:651`, execution-mode fee labels (`ExecutionModeToggle.tsx:33`, `DCABudgetConfigForm` post-only ~0.60%). No SaaS billing yet, so no fee gap today.
- **Marketing bans: no guaranteed returns, no unchecked testimonials.** Source: FTC + SEC Marketing Rule. Product: keep EULA §6 "NO guarantees" language into all landing pages. Gap: future landing page (Phase 3, unchecked) is where this risk lands.

## 4. Safety (kill switches, limits, erroneous trades)

- **Global + per-account kill.** Plausible source: CFTC risk-control concepts / exchange self-trade rules applied by analogy; duty of care to users. Product: visible panic button + automatic drawdown kill. Evidence HELPS: [panic_sell_router.py](backend/app/position_routers/panic_sell_router.py:151) (stops bots/rebalancers/auto-buy, MFA-gated, RBAC `POSITIONS_WRITE+BOTS_WRITE`), [prop_guard.py](backend/app/exchange_clients/prop_guard.py:254) (persisted kill, daily/total drawdown, spread deferral, fail-closed on DB outage), `PropGuardStatus` + `RiskAlertsManager` UI. Gap: PropGuard wraps prop-firm clients; confirm equivalent drawdown kill covers plain self Coinbase spot (risk presets in `risk_presets.py` are strategy-shape, not account kill).
- **Per-bot/position limits + erroneous-trade guards.** Product: size caps, slippage/depth guard, post-only option, confirm on high-slippage close. Evidence HELPS: `execution_mode.py` (single authority), `book_depth_guard`, `DCABudgetConfigForm` slippage-guard fields, `position_actions_router` slippage block + `SlippageWarningModal`. Gap: no documented erroneous-trade policy (who eats a fat-finger/API-duplicate loss; cancel-and-notify flow).
- **Trigger:** self-only useful; SaaS = expected control set; outside capital = auditor-tested.

## 5. Stewardship (only when managing others' money)

- **Big line: today = self-trade + paper for others; outside capital changes everything.** Plausible source: Advisers Act registration/fiduciary duties; CFTC CPO/CTA; Securities Act (pooled vehicle); broker-dealer/custody rules. Product implication: do NOT pool funds, share P&L, copy-trade others' live accounts, or take performance fees without counsel — that is the registration cliff. Evidence: per-user isolation + paper toggle is the right architecture; `MULTI_USER_AUDIT_PLAN.md`/RBAC (`Perm`, account isolation) help but do NOT authorize managing others' money.
- **If ever reached: best execution, conflicts, no commingling.** Source: fiduciary/exchange duties. Product: route disclosure (market vs post-only maker choice already in `ExecutionModeToggle`), fee/conflict disclosure, strictly segregated accounts/keys, per-account audit trail. Evidence HELPS: [realmoney_audit.py](backend/app/services/realmoney_audit.py:1) (JSONL per-order subsystem attribution — keep, extend retention for paying users).

## 6. Agreements (ToS/EULA essentials)

- Existing EULA covers: license scope, age 18+, user responsibility/assumption of risk, release + indemnity, AS-IS/no warranty, liability cap ($100/12-mo paid), FL governing law, severability, unilateral modification — [Login.tsx §§1–17](<frontend/src/pages/Login.tsx:845>). Gaps for lawyer: add (a) ToS + Privacy Policy standalone pages before SaaS (both unchecked in COMMERCIALIZATION Phase 3); (b) exchange-ToS compliance clause (no API abuse/rate-limit evasion); (c) termination/suspension + data-export on ban; (d) class-action/fee-shifting review of cap + release (enforceability varies by state); (e) versioned acceptance record.

## 7. Records

- Keep: real-money order audit (`real_money_trades.log` + journald), terms-acceptance timestamps, backtest parameters vs live config, fee-tier snapshots. Evidence HELPS: `realmoney_audit.py`, `BacktestRequest.fee_pct`, `strategy_config_snapshot`/`execution_override`. Gaps: no stated retention period; paper-vs-live tagging in exports; tamper-evident storage for paying users; tax-report export disclaimer (gains/losses are user-computed).

## 8. Breach / incident notification

- Plausible source: state breach-notification laws (all 50) + state AG/privacy duties; Coinbase key exposure = credential breach. Product: written incident plan (rotate ENCRYPTION_KEY, force key rotation, notify users/regulators), security contact, status page. Gap: none found in code (cookie consent exists, no breach playbook/privacy policy). Self-only = low urgency; SaaS = draft before first paying user.

# Open questions for the lawyer

1. Does SaaS-for-own-keys need RIA/CTA/CPO analysis, and where is the copy-trading/pooled-funds line?
2. Money-transmitter risk if we ever touch funds vs pure self-hosted key model?
3. Which states' UDAP/breach rules govern (FL EULA vs user states)?
4. Enforceability of liability cap/release for trading losses; arbitration vs Hillsborough courts?
5. Performance-marketing substantiation file needed before publishing any backtest/live numbers?
6. Required records/retention once charging subscriptions or touching others' accounts?
7. DEX private-key auto-signing language: heightened custody warning needed?
