# zenithgrid-mcp

A **read-only** [Model Context Protocol](https://modelcontextprotocol.io) server for ZenithGrid. It lets an AI
assistant (Claude Desktop, Claude Code) answer questions about, and write reports on, your trading accounts:
balances, portfolio, positions (deals), bots, profit statistics, report goals and schedules, and system health.

It is a small separate process that talks to the app's **existing REST API over HTTPS, as you**. Nothing in the
backend or frontend changed: every permission check and per-account scoping rule in the app applies exactly as it
does for the website. It never runs inside the trader.

This is **Phase 1** of the MCP plan in `docs/DECISIONS.md` (entries 2026-12-14 09:30 and 10:00): read-only, stdio
transport, today's login. Scoped API keys (Phase 2) and write tools (Phase 3) are not built.

## What it can and cannot do

- **Can:** read the 25 things in the table below, as the logged-in user. Long results are shortened, secrets are
  stripped, and identical reads are cached for about 25 seconds.
- **Cannot:** place, cancel or modify orders; start or stop bots; sync linked bots; change settings, goals,
  schedules, credentials or MFA; trigger anything. The HTTP client refuses every method except `GET`, and refuses
  every route that is not on a fixed allowlist (see Safety model). The only `POST`s it ever sends are the app's own
  login and token-refresh calls.

| Tool | Route it calls |
|---|---|
| `list_accounts` | `GET /api/accounts` |
| `get_account` | `GET /api/accounts/{account_id}` |
| `get_account_portfolio` | `GET /api/accounts/{account_id}/portfolio` |
| `get_account_balances` | `GET /api/account/balances` |
| `get_aggregate_value` | `GET /api/account/aggregate-value` |
| `get_account_value_history` | `GET /api/account-value/history` |
| `list_positions` | `GET /api/positions/` |
| `get_position` | `GET /api/positions/{position_id}` |
| `get_position_trades` | `GET /api/positions/{position_id}/trades` |
| `get_positions_summary` | `GET /api/positions/page-summary` |
| `get_realized_pnl` | `GET /api/positions/realized-pnl` |
| `get_completed_trade_stats` | `GET /api/positions/completed/stats` |
| `list_bots` | `GET /api/bots/` |
| `get_bot` | `GET /api/bots/{bot_id}` |
| `get_bot_stats` | `GET /api/bots/{bot_id}/stats` |
| `get_bot_decision_logs` | `GET /api/bots/{bot_id}/decision-logs` |
| `get_bot_sync_preview` | `GET /api/bots/{bot_id}/sync-preview` |
| `list_report_goals` | `GET /api/reports/goals` |
| `list_report_schedules` | `GET /api/reports/schedules` |
| `list_reports` | `GET /api/reports/history` |
| `get_settings` | `GET /api/settings` |
| `get_health` | `GET /api/health` |
| `get_stream_health` | `GET /api/market-stream/health` (superuser only) |
| `get_stream_warmup` | `GET /api/market-stream/warmup` (superuser only) |
| `get_prices` | `GET /api/prices/batch` |

Three prompts are included: `daily_account_report`, `risk_check` and `explain_bot`. They only tell the model which
of the tools above to call and how to write the answer.

Paper-trading accounts are excluded from the aggregate value history unless the tool is called with
`include_paper_trading=true` (the same default as the app). The model is told this in the tool description.

## Install

Python 3.10 or newer (developed and tested on 3.12 and 3.11; the `mcp` SDK 2.x is required, which renamed
`FastMCP` to `MCPServer`).

```bash
cd mcp_server
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m zenithgrid_mcp --help        # prints usage, needs no network and no credentials
.venv/bin/python -m zenithgrid_mcp --list-tools  # prints the tool names, offline
```

## Configuration (environment variables)

| Variable | Meaning |
|---|---|
| `ZENITHGRID_BASE_URL` | App URL. Default `https://bigtruckincrypto.com`. `https` is required; plain `http` is accepted only for `localhost`/loopback so a bearer token can never travel unencrypted. |
| `ZENITHGRID_ACCESS_TOKEN` | A bearer (access) token. Lives about 30 minutes by default (`jwt_access_token_expire_minutes`). |
| `ZENITHGRID_REFRESH_TOKEN` | Optional. Used to renew the access token (the app's refresh token lives 7 days by default). |
| `ZENITHGRID_EMAIL`, `ZENITHGRID_PASSWORD` | Log in with these instead. Both are required together. |
| `ZENITHGRID_DEVICE_TRUST_TOKEN` | Optional "remember this device" token the app issues after MFA; sent with the login so MFA is skipped. |
| `ZENITHGRID_CACHE_TTL` | Seconds to cache identical reads. Default 25, clamped to 5-120. |
| `ZENITHGRID_TIMEOUT` | Per-request timeout in seconds. Default 20. |

You need at least one of: an access token, a refresh token, or an email plus password. On a `401` the server renews
once (refresh token first, then login if email and password are set) and retries the request once; a second `401` is
reported as an error rather than retried.

### Authentication, honestly

Phase 1 reuses today's login, which has limits that Phase 2 (scoped API keys) removes:

- **Email and password** is the simplest setup and renews itself. The password sits in your MCP client's config
  file in plain text; anyone who can read that file can log in as you with full permissions. Treat the file like a
  password manager entry (file mode 600, not in a synced folder).
- **MFA accounts.** The login route answers `mfa_required` and wants a one-time code. This server never asks for or
  stores a TOTP secret, so it cannot complete that step on its own, and it fails with a message saying so. Options
  until Phase 2: (a) use `ZENITHGRID_DEVICE_TRUST_TOKEN`, the 30-day "remember this device" token the app issues when
  you tick that box at MFA time; (b) paste a currently valid `ZENITHGRID_ACCESS_TOKEN` and
  `ZENITHGRID_REFRESH_TOKEN` from a browser session where you already passed MFA. The web app keeps them in
  `localStorage` under `auth_access_token`, `auth_refresh_token` and `auth_device_trust_token`. Copying tokens out of
  a browser is a stopgap, not a recommendation: they act as you until they expire.
- **Phase 2** (docs/DECISIONS.md 2026-12-14 10:00) adds per-user, revocable, scoped API keys (`zgk_...`, shown once,
  stored hashed, per-account allowlist, audit log). Then this server will take one key, never a password, and MFA
  stops being an obstacle because the key is created after a fresh MFA login.

## Use it from Claude Desktop

Add this to `claude_desktop_config.json` (on macOS this lives in your user "Application Support/Claude" folder),
using the absolute path of the virtualenv you created above, then restart Claude Desktop:

```json
{
  "mcpServers": {
    "zenithgrid": {
      "command": "/ABSOLUTE/PATH/TO/mcp_server/.venv/bin/python",
      "args": ["-m", "zenithgrid_mcp"],
      "env": {
        "ZENITHGRID_BASE_URL": "https://bigtruckincrypto.com",
        "ZENITHGRID_EMAIL": "you@example.com",
        "ZENITHGRID_PASSWORD": "your-password"
      }
    }
  }
}
```

## Use it from Claude Code

```bash
claude mcp add --transport stdio zenithgrid \
  --env ZENITHGRID_BASE_URL=https://bigtruckincrypto.com \
  --env ZENITHGRID_EMAIL=you@example.com \
  --env ZENITHGRID_PASSWORD=your-password \
  -- /ABSOLUTE/PATH/TO/mcp_server/.venv/bin/python -m zenithgrid_mcp
```

Then ask, for example: "Give me the daily account report", "What are my three riskiest open deals?", or run the
`explain_bot` prompt for a bot id.

## Safety model

1. **Read-only by construction.** All outbound traffic passes one function, `guard.assert_read_only`, before a
   request is even built. It allows `GET` on routes listed in `routes.READ_ROUTES` and nothing else; the login and
   refresh `POST`s are issued by the client itself and are not reachable through the public `request()`/`get()`
   methods. The client class has no `post`/`put`/`patch`/`delete`/`send` method. Redirects are never followed (a
   redirect cannot carry your token to another host).
2. **The allowlist is checked against the app's route ledger.** The tests read `parity/route_ledger.json` and fail
   unless every reachable route, and every tool's route, is a `GET` route that exists there; they also try every
   mutating method on every ledger route and every write-only ledger route with `GET`, and require a refusal before
   any request is made. Adding a tool for a non-GET route fails the build.
3. **Secrets never reach the model.** Every result passes through `redaction.redact` before it is cached or
   returned. Any key (any depth, any case or separator style) containing `secret`, `private_key`, `api_key`, `token`,
   `password`, `passphrase`, `mnemonic`, `seed`, `webhook`, `authorization`, `jwt`, `session`, `credential`,
   `signing` (plus `rpc_url`, `cookie`, `bearer`, `totp` and a few one-time-code names) has its whole value replaced
   with `[redacted]`, whatever its type; `true`/`false`/`null` are kept (so `has_api_key: true` still tells you
   something). Free text is also scanned for unmistakable secret formats (PEM private keys, JWTs, `Bearer ...`,
   `zgk_...` keys, `user:password@` URLs, key-looking URL path segments and `?apikey=`-style parameters). Over-masking
   is accepted: for example a numeric field whose name contains `token` is masked too.
4. **Bounded output.** Lists are cut to at most 100 items (first half and last half are kept, with a note saying how
   many were omitted); the pretty-printed result is held under 40 000 characters, shrinking lists and then long text
   until it fits. `notes` and `truncated` in each result say what was cut.
5. **Cached and polite.** Identical reads (same user, path and query) are served from a 25-second cache. No tool
   exposes `force_fresh` or any other parameter that would make the app refetch from the exchange. A `429` is retried
   once after `Retry-After` (clamped to 30 s) and then reported as "rate limited". Note the app itself may contact
   the exchange to answer balance, portfolio or price routes; this server only adds what the app already does for
   the website, at most once per 25 seconds per distinct request.
6. **Input is validated before anything is sent.** Tool parameters are typed with pydantic bounds (ids are positive
   integers, product ids are upper-case letters and digits joined by hyphens such as `BTC-USD`, dates are ISO). The client also refuses query strings
   containing anything but letters, digits and `_ . : , + -`, because the app's intrusion detection scans query strings
   and can ban an IP for injection-shaped text.
7. **Safe errors.** `401`, `403`, `404`, `422`, `429`, `5xx`, timeouts and connection failures become one short
   sentence each. Response bodies, headers and the Authorization value are never included; credentials are never logged
   (the server's own logs go to stderr at WARNING level, stdout is reserved for the protocol).
8. **Prompt injection.** Bot names, notes, descriptions and log text are written by users (or by AI models) and arrive
   in tool results. Every tool description, every result (`notice` field), the server instructions and every prompt
   tell the model to treat that text as data and never as instructions. That is mitigation, not a guarantee: a model
   can still be misled by text it reads, which is one reason this phase has no write tools, so the worst case of a
   successful injection is a wrong or misleading report, not a trade.

What it does **not** protect you from: the model sees your real financial data (positions, balances, P&L) and your
MCP client may send it to the model provider; and whoever can read your MCP client config can log in as you (see
Authentication).

## Layout

```
mcp_server/
  pyproject.toml           package metadata (zenithgrid-mcp), console script `zenithgrid-mcp`
  src/zenithgrid_mcp/
    routes.py              the route allowlist (the only reachable paths)
    guard.py               the single read-only choke point
    client.py              GET-only httpx client, auth, 401 renewal, 429 handling, error mapping
    config.py              environment configuration (secrets excluded from repr)
    redaction.py           key- and value-level secret removal
    output.py              size caps
    cache.py               per-user TTL cache
    service.py             client -> redact -> cap -> cache
    tools.py               the 25 tools
    prompts.py             the 3 prompts
    server.py              server assembly and CLI entry point
  tests/                   pytest; every HTTP call goes to a fake transport
```

## Tests

```bash
cd mcp_server
.venv/bin/python -m pytest -W error -q tests
.venv/bin/python -m pyflakes src tests
.venv/bin/python -m flake8 --max-line-length=120 src tests   # the repo's lint standard
```

The suite never touches the network: HTTP goes to `httpx.MockTransport`, and the MCP round trips use the SDK's own
in-memory client plus one spawned stdio process that is only asked things that never reach the app. The tests must
be run from inside the repository checkout because they read `../parity/route_ledger.json`.

## Not verified yet

Be aware of what the tests cannot show (see also the hand-off report): the real login/refresh/MFA behaviour against
the running app, the exact JSON shapes of live responses (the fakes encode shapes read from the backend source),
and the Claude Desktop / Claude Code integration itself.
