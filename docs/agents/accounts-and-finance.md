# Accounts and financial calculations

## Always be wary of cross-account contamination (HARD RULE)

Every balance, position, budget, soft-ceiling, P&L, cache, or aggregate
calculation **must be scoped to a single `account_id`** — never just `user_id`,
and never unscoped.

A single user owns **multiple accounts** (several exchanges + paper accounts).
"Scoped to the user" is therefore NOT enough: a real Coinbase account's budget
must never include a paper account's positions, and vice-versa. This was a real
bug — a USD bot on a ~$50 account showed a ~$17,685 budget base because the
market-budget calc summed every USD-quoted position across all accounts and
users (root cause: an exchange client built without `account_id`).

Concretely:
1. Any DB query touching `positions`, `bots`, `trades`, `orders`, or balances
   must filter by `account_id` (join `bots.account_id` when starting from
   positions).
2. Any cache key for per-account data must include `account_id` in the key — a
   `None`/`"none"` suffix leaks across **all accounts and all users**.
3. Any exchange client built from an `Account` must pass `account_id=account.id`
   into `CoinbaseCredentials` / the client config so downstream calls inherit
   the scope.

When you add or modify any of these paths, write a test proving a second account
(same user, *and* a different user) does not bleed in, and run the
`multiuser-security` agent. Reference regression:
`backend/tests/services/test_portfolio_service.py::TestGetCoinbaseFromDbAccountScoping`.

## One source of truth for financial calculations (HARD RULE)

Budget, soft-ceiling, DCA-multiplier, per-position sizing, fee, and P&L formulas
must have ONE authoritative implementation. Don't inline a formula at a call site
when a shared helper exists; don't let two backend paths (batch vs single-pair vs
bidirectional) each re-derive the same split. When a calc must exist on both the
Python engine and the TypeScript UI, **the backend is authoritative** — the UI
prefers the backend's computed value (e.g. `Bot.soft_ceiling_effective_max`) and
uses its local copy only as a live-edit preview / loading fallback, with a test
asserting TS↔Py parity. Guard divide-by-zero / not-yet-loaded inputs by returning
"not computable" and falling back to the authoritative value — never let
`x/0 → Infinity` silently clamp to a default.

Why: in one June-2026 session, three separate bugs (the editor showing a `20`
ceiling and a `$1` base order while the engine used `1` and `$1.83`) all traced to
divergent copies of the same soft-ceiling / multiplier / sizing math.
