# Decision log

Newest first. Louis (CEO) sets direction and delegates prioritization; Claude (orchestrator) decides,
drives the work, keeps Louis informed with short updates, and records each decision here with the reason.
Only things that need a physical action or a spend decision go to Louis.

## 2026-12-15

**Reconciled `fix/installer-venv-selfref` into v5.0.6; old branch deleted after merge.** Diffed the parked
Windows/Nuitka branch (16 commits) against v5: the hand port in 0c7339a8 already carries the venv
self-reference fix, `python -m pip`, the cross-platform verifier, UTF-8 wizard serving, and every MSVC/Nuitka
memory lever (`/Zm2000`, MSYS2 CL guard, `--disable-ccache`, `--jobs=1 --low-memory`, throwaway Redis and JWT
secret for verification), in several places improved (wizard-token redaction, shared verifier deadline,
SHA-pinned actions, constant-time token compare). The one functional piece the port dropped was the Defender
workspace exclusion in `build-installers.yml`; v5.0.6 restores it with its README rationale, since a Defender
kill seconds after launch is indistinguishable from a crashed verify step and no verifier retry can fix it.
The branch's remaining deltas were superseded by main and were not replayed.

## 2026-12-13

**Authority.** Louis: "I want you to decide prioritization. I'm trying to just be the CEO. Drive most things you
ask me for and just keep me informed and document your decisions." From now on: decide and act, report after,
record here. Ask only for physical actions, money, or something outside the stated goals.

**Ship rust-0.9.82, not rust-0.9.81.** rust-0.9.81 (sync-to-linked for bots, goals, schedules) never finished
activation: three live-parity smoke runs failed for causes unrelated to the new routes. The tag stays as history;
rust-0.9.82 includes it plus the fixes below. Prod stayed on rust-0.9.80 (the activation script restored it each time).

**Fixed the causes, did not weaken the gate.** (1) Rust abandoned requests it hands to Python after 30 s, but
Python's account 2 portfolio takes 10 to 38 s (nginx allows 300 s, the UI waits 45 s): delegate timeout is now 60 s.
(2) The smoke token lived 5 min and the run took longer: now 30 min. (3) Activation waited 10 s for Rust to listen but
a slow S3 brand read delays startup ~16 s: now waits up to 60 s. Each has a test that fails when reverted.

**Frontend rc.7.** The bot editor's Budget Percentage inputs used step 0.1, so the browser blocked saving the
two-decimal values the Bot Budget Rebalancer writes (33.33). Now step 0.01. Deployed as frontend-v5.0.0-rc.7;
public bundle hash matches the build.

**Backstop.** A lean, health-only check runs every 7 minutes (session-only): looks for finished or silent workers,
stalled gates, mid-mutation worktrees, and read-only prod health. It reports to Louis only when something changed or
is wrong. Reason: a finished worker sat unnoticed for 2.5 hours behind an "interim" notification.

**Panic-sell and conversion status routes hotfixed, then pinned (rust-0.9.83).** The route classification found that
`GET /api/positions/panic-sell-status/{task_id}` and `GET /api/account/conversion-status/{task_id}` were served by Rust, whose
task store is always empty because the POSTs that create those tasks run on Python (PanicSellModal polls the first one).
Verified in code and in the live nginx map, then fixed live within minutes by pointing both lines of
`/etc/nginx/zenithgrid/rust-routes.conf` at Python (backup `rust-routes.conf.bak-claude-20261213-panic-status`), and made
permanent by pinning both in `parity/ledger.py` with a test (tag rust-0.9.83). Reason for acting without asking: a panic
sell is the one flow where a wrong progress screen is costly, and the change is reversible and tiny. The backstop and a
watcher re-apply the hotfix if an older release's activation puts the lines back before 0.9.83 lands.

**Next Rust slices (from docs/RUST_ROUTE_CLASSIFICATION.md, my order):** (1) link/copy-to-account family, 4 new routes
(~30 h); (2) permission gates on transfers, sessions, propguard reset, PUT /api/bots/rebalancer, plus absolute
grace_safety_orders on PATCH positions/{id}/settings, and certify three bot routes (~20 h); (3) unpin 8 report goal and
schedule routes (~12 h). Tier C (exchange, cache, outbound) and Tier D (trader-bound) are not started. About 14 routes
have no caller in the frontend or scripts and are retire candidates (confirm no external consumers first).

**Deploy source stays v5 tags** (decided 2026-12-13 earlier): a v3.x deploy would revert the live v5 frontend.

## 2026-12-14 10:00 user API keys (Louis: "standard API key access for users to their accounts"): first-class feature, MCP P2 rides on it

Requirement: every user can create API keys for their own accounts and use them from any HTTP client (and from MCP). Decision: one
scoped, revocable API-key system serves both, so MCP phase 2 IS this feature. Design (defaults, to be security-reviewed before build):
key format `zgk_<id>_<secret>` sent as `Authorization: Bearer` (the auth layer tells it from a JWT by prefix); store only a hash of the secret
(constant-time compare), shown once at creation with a prefix kept for display; per key: name, scopes (`read`, plus the existing permission
names such as bots:write, preferences:write, reports:write; `orders:write` off by default), optional account allowlist (rule 12), optional
expiry, last-used time and IP, per-key rate limit, instant revoke; every call written to an audit log. A key never grants admin and can never
change credentials/MFA/password, create or list other keys, or manage sessions; creating a key needs a fresh login (and MFA if enabled).
Order-placing, cancelling and panic-sell routes stay out of reach of keys until explicitly designed. Needs: a new table (migration: backup,
stop writers, migrate PostgreSQL alone per CLAUDE.md), the auth check in BOTH backends (Python and Rust serve different routes behind the
same nginx map, so a key must authenticate identically on both; parity tests incl. revoked/expired/wrong-scope/other-user/other-account),
a settings page to manage keys, user-facing API docs (OpenAPI is the base), and a multiuser-security review. Because it is security-critical I
will use a one-shot higher-thinking design/abuse consult (allowed for hard design choices) before the build. Depends on the v5.0.0 Python
release path. Sequence: v5.0.0 first, then keys design review, then the build slice, then MCP P2/P3 on top; MCP P1 (read-only, today's login)
can start earlier.

## 2026-12-14 09:30 MCP access to the app (Louis's request): not built yet, planned in phases

Finding: no MCP server exists in this app or in any note; the only MCP mentions in the repo are about our own coding agents' seat configs.
Possible: yes. Design: a small separate MCP server process (official Python MCP SDK) that calls the app's existing REST API as the user,
so every validation, permission (RBAC) and account-scoping rule applies unchanged; it never runs inside the trader. Phases:
(1) READ-ONLY, stdio transport for Claude Desktop/Claude Code: accounts, balances, portfolio, positions/deals, bots and status, P&L and
reports, settings, linked-bot sync state, market/stream health; plus ready-made "report" prompts. No server change needed beyond
a login token (but JWT access tokens are short-lived, so phase 2 adds proper tokens).
(2) SCOPED API TOKENS (Python server change, needs the v5.0.0 Python release path): per-user revocable tokens with scopes
(read, bots:write, preferences:write...) mapped to the existing permission names, shown once, stored hashed, with an audit log of every MCP call.
(3) WRITE TOOLS behind scopes: start/stop a bot, change budget percentage and bot/goal/schedule toggles and settings, sync linked bots;
live accounts keep the explicit live-risk acknowledgement; every write returns what changed. NOT included at first: anything that
places or cancels orders (market sell, panic sell, force close).
(4) REMOTE endpoint (streamable HTTP behind Cloudflare, OAuth) for Claude mobile/web connectors.
Safety rules: never return secrets (API keys, wallet keys, tokens); treat tool output text (bot names, news) as data not instructions;
rate-limit; respect Coinbase usage thresholds (cached reads, no exchange calls from read tools beyond what the app already does).
Open questions for Louis (defaults chosen so work is not blocked): which AI client(s) (default: Claude Desktop and Claude Code via stdio first);
which settings may be toggled (default: bots start/stop and budget %, goal/schedule enable flags, notification prefs).

## 2026-12-14 09:00 DeFi account portfolio latency (10 to 38 s): analysis and plan

Analysis: docs/PORTFOLIO_LATENCY_ANALYSIS.md. Root cause (by code): the DEX portfolio path (portfolio_fetch_service.get_dex_portfolio)
has no result cache and no single-flight, so every poll and every window focus recomputes 12 serial token balance reads (3 blocking RPC
calls plus a sleep each) and serial CoinGecko price requests (0.5 s sleep each, 10 s timeout); the missing-price token is never
negative-cached; the RPC library's default 30 s timeout and 5 retries give a ~35 to 40 s tail under 429s. Python only; Rust delegates
this route, so no Rust change.
Decision, in order: P0 timing logs per stage; P1 result cache with single-flight and stale-while-revalidate keyed by account_id, chain,
wallet and rpc (rule 12; a wallet edit invalidates it); P3a negative cache for tokens with no price. Then, as separate slices: P2 bounded
parallel balance reads (risk: more RPC 429s, so after measuring), P4 web3 timeout/retry kwargs plus an overall deadline, P5 release the DB
connection before I/O and fix the ETH/BTC price lookup (`limit(1)` runs before the credential check, so ETH can price at 0).
Not changing the price source (CoinGecko) now: a Coinbase-first source would change displayed valuations; revisit only if Louis asks.
Side findings to fix later: web3 error text can leak a keyed rpc_url into logs (secret in logs), and the same token list is defined in two places.
These Python changes ship in v5.0.x after v5.0.0 (they need the Python release path above).

## 2026-12-14 08:30 v5 becomes the trunk: Option A, first full release `v5.0.0` (queue item 6 decided)

Analysis: docs/PYTHON_RELEASE_PATH.md. Facts: history is one straight line (release/v3.x tip v3.70.22 < main < feature/v5), so main
fast-forwards to v5; v3.70.22 -> v5 changes only 8 Python app files with no migrations, requirements, model or unit-file changes;
no tag/deploy tool limits the major version (the "validator through v4" was only scripts/check_purpose.py LINE_ENUM).
Decision: cut a dedicated release commit (CHANGELOG `[v5.0.0]`, docs/architecture/index.json version) that carries NO other tag
(git describe picks the alphabetically first tag on a commit, and the tip carries rust-*, which would make the app report `rust-0.9.8x`
as its version and make zgctl refuse), fast-forward main to it, tag `v5.0.0` (admin bypass of the tag ruleset), build
frontend/releases/v5.0.0 from that tag, then `python3 deployment/zgctl.py deploy v5.0.0` (dry run, then --yes; restarts web and
trader, one quote warmup, no migration, so no DB backup needed; all accounts are paper). Track warmup until it plateaus. Rollback:
checkout v3.70.22 + `zgctl.py restart web trader --yes`; NEVER `zgctl deploy v3.70.22` (it would activate the v3 frontend and revert the UI).
Timing: after rust-0.9.86 is live and the stream is at plateau, never overlapping a Rust activation. Afterwards: retire
release/v3.x later (admin protection lift; keep tag v3.70.22 and fix/installer-venv-selfref), update CLAUDE.md/AGENTS.md/DEPLOYMENT.md
text that still says "prod ships v3 tags from release/v3.x", flip the CI default base to main, add v5 to check_purpose.py, and ship
the git-describe tie hardening (`--match 'v[0-9]*.[0-9]*.[0-9]*' --exclude '*-*'`) in Python + Rust together. This also unblocks
every Python half of dual-implementation work (cross-owner sync, transfers tz fix, session de-dup, link-group cleanup).

## 2026-12-14 07:00 cross-owner linking and syncing (Louis's rule, adopted)

Louis: copying a bot onto another account you manage is fine; syncing goes manager -> managed only, never the reverse, unless
manager access was granted in both directions. Decision: adopt it, expressed as ONE permission rule instead of a direction flag:
a sync is a push started by the caller, and it may write to a sibling bot/goal/schedule only if the caller has ACTIVE WRITE access
to that sibling's account (owner, or active manager membership). Manager -> managed then works, managed -> manager is refused
(the owner has no write access to the manager's account), and two-way manager grants make it work both ways.
Today (rust-0.9.82+, Python identical): siblings must also have the same owner as the source, so a cross-owner twin (created by a
manager's link/copy-to-account, owned by the account's owner) never syncs and is hidden from linked_account_ids. Work to do, in
BOTH backends together with parity tests: (1) replace the same-owner sibling filter with the write-access filter in sync_to_linked,
sync-preview, link metadata/in_sync maps, and the unlink lone-survivor cleanup (group counts must stop being owner-only; a pair
across owners must not be dissolved by the helper added in rust-0.9.80); (2) never push owner-specific fields across owners
(wallet_address, rpc_url, dex_router; secrets are already excluded); (3) keep the live-risk acknowledgement; (4) tests: manager push
works, owner push back is refused, revoked/expired manager refused, bidirectional grant, third owner untouched, previews match.
Blocker: the Python half cannot reach prod until the Python release path (queue item 6) exists; Rust serves these routes in prod
now. Sequence after the permission-gate slice.

## 2026-12-14 05:00 branch and PR hygiene

Closed all seven dependabot PRs (#48 to #54) with a comment and deleted their branches: every target version is already in
feature/v5 (react-router 7.18.7, minimatch 11.0.10, typescript-eslint 8.74.0, follow-redirects 1.16.3, cross-spawn 7.1.2,
postcss-selector-parser 6.1.6, rustls 0.23.46, jsonwebtoken 10.3.0), checked against the lockfiles. Reversible (reopen a PR).
Remote branches now: main, feature/v5, release/v3.x, fix/installer-venv-selfref.
KEPT on purpose: `fix/installer-venv-selfref` is NOT folded into v5 (16 commits, none matched by patch-id, installer files still
differ; Codex ported that work by hand). It is the Windows/Nuitka CI work Louis parked ("we'll circle back"); revisit it with
that work and diff it against v5 before deleting. `release/v3.x` stays until the trunk plan (item 6 below) decides how Python
releases are tagged. Local-only old-history branches (backup/*, docs/*, merge/*, prep/*, ...) are still to prune.

## 2026-12-14 04:45 UPDATE: rust-0.9.84 SHIPPED (supersedes the manual-state warnings in the 2026-12-13 STOPPING POINT)

rust-0.9.84 is live (live parity 223/223 on the first compare, no retry needed; 319 of 415 routes on Rust; shadow stream healthy;
benchmark docs/rust_perf/rust-0.9.84.json merged, which also stands as the record for rust-0.9.82 and 0.9.83, neither of which
has its own). It carries: the panic-sell and conversion status pins (the two routes are no longer in the generated nginx map, so
nginx sends them to Python with no hand edit; verified), the nginx asset cache fix (host now has `max-age=300` without `always`,
installed from the repo), Rust probe pacing with a 429 retry, and the live-smoke retry for Coinbase-probing routes.
The hand-edited nginx pins in the 2026-12-13 STOPPING POINT are therefore OBSOLETE; the backstop's safety net for them can go.
Still true from that section: ship with `ship-rust.sh` from a detached worktree; check `readlink ~/ZenithGrid-rs/current` and
port 8200 before trusting a "health check failed" message; ssh to the host by Tailscale IP 100.124.187.80 when fedora.local flaps.

## 2026-12-14

**Page error ("Failed to fetch dynamically imported module", MarketSentimentCards chunk) validated, rolled forward.**
While Claude was out of budget another agent and Louis cleared Cloudflare, hand-edited the host nginx asset header from
`max-age=31536000, immutable` to `max-age=300`, and rolled the live frontend back to v3.70.22 (built at 23:33 from the Mac
main checkout; nothing was pushed to git). Findings: frontend-v5.0.0-rc.7 itself is intact (127 files, 119 chunk
references, 0 missing). The real cause was our nginx config: `add_header Cache-Control "...immutable" always;` on
`/assets/` also stamped 404s, so a request for a chunk that was missing at that instant (a tab on the previous release
during a swap, or a probe) was cached by Cloudflare for a year and stayed broken after the file existed. Claude restored
rc.7 (Louis wants v5 and the Budget Percentage fix), verified all 119 assets return 200 with the right content type on both
domains, and committed the permanent fix (no `always`, 300 s) with a guard test (44a2cd4e7). That repo file is installed by the
next Rust activation, so it also stops the activation script from reverting the host hand-edit.
Lesson (mine): never `curl` an asset URL that may not exist yet; the 404 got cached on the bot domain for a few minutes.

**Host maintenance window 2026-12-13 22:42 to about 23:3x** was `fedora-host-update.sh` (not an outage): it stopped the
Python web, trader, Postgres and Valkey on purpose and restored them. All services were back and healthy by 02:27 (uptime 6
weeks, warmup 1490/1513, gap 0, 0 trader errors, nginx pins intact).

**No benchmark for rust-0.9.82/0.9.83.** The benchmark calls Coinbase-backed routes, and the 0.9.82 smoke runs had just throttled
the stream. The benchmark of the next shipped tag (rust-0.9.84) will stand as the record for all three.

**Next release is rust-0.9.84, not 0.9.83**, because it must also carry the nginx fix above and the smoke robustness fixes
(Rust untradable probe pacing and 429 retry; live_parity retry of a differing exchange-probing route). rust-0.9.83 stays
tagged and unshipped.

### STOPPING POINT 2026-12-13 ~22:40 PT (history; superseded by the 2026-12-14 04:45 update above) (Claude at 91% usage; Louis asked for a stable stop)

**Prod state (verified):** rust-0.9.82 live (live parity 223/223, 321 of 415 routes on Rust incl. the three sync-to-linked
routes, 60 s delegation timeout). Python web and trader unchanged (host checkout v3.70.22). Frontend rc.7 live. All five
services active, public site 200. Stream warmup was recovering from the 8:40 PM 5G-hotspot outage plus my smoke runs
(1263 -> 1463 of 1513 series ready within minutes); trading evaluation never blocked; all accounts paper.

**Manual state on the host that is NOT in the live release (important):** `/etc/nginx/zenithgrid/rust-routes.conf` has
`GET /api/positions/panic-sell-status/{id}` and `GET /api/account/conversion-status/{id}` pointed at `zg_python` by hand
(backups `rust-routes.conf.bak-claude-20261213-panic-status` and `...-status2`). ANY Rust activation of a release older than
rust-0.9.83 reinstalls the map and puts them back on Rust, which breaks panic-sell progress polling. rust-0.9.83 (tagged
and pushed, on feature/v5) carries the permanent ledger pin; ship it next. Until then, after any activation re-apply the
two `zg_python` lines, `sudo nginx -t`, `sudo systemctl reload nginx`, then check `x-zenith-backend` is not `rust`.

**Not done yet, in this order:**
1. Benchmark for rust-0.9.82 was NOT recorded (held back on purpose: it hammers routes, and the stream's repair budget was
   throttled by my smoke runs). Once warmup is at plateau: on the host `python3 ~/ZenithGrid-rs/releases/rust-0.9.82/bench_routes.py
   ~/ZenithGrid-rs/releases/rust-0.9.82/route_ledger.json --tag rust-0.9.82 > docs/rust_perf/rust-0.9.82.json`, then
   `python3 deployment/rust/perf_report.py` and commit both on a bench branch.
2. Fix the release smoke's two weaknesses BEFORE shipping again (each failed attempt makes real Coinbase calls and tripped
   429s that dented the stream): (a) Rust `untradable.rs` probes ~14 public products in a burst after every restart (cold
   in-process dead cache) so Coinbase answers 429 and the answer is incomplete; pace the probes and retry 429 once;
   (b) `live_parity.py` should retry a differing result once after a pause for routes that probe Coinbase
   (untradable-positions, accounts/{id}/portfolio). Workaround used tonight: a copy of the activation script that warms
   the cache before the unchanged smoke, kept on the host at `~/ZenithGrid-rs/tmp/activate-warm-0982.sh` (run it with the
   tag; it is the stock script plus a two-call warm-up before the smoke).
3. Ship rust-0.9.83 (`deployment/rust/ship-rust.sh rust-0.9.83` from a detached worktree with `backend/venv` symlinked and a
   free PARITY_PG_PORT). Check `readlink ~/ZenithGrid-rs/current` and port 8200 health before trusting a "health check
   failed" message: a slow S3 brand read once delayed Rust's startup by 16 s (fixed in 0.9.82's activation wait).
4. Next Rust slice: bot link-to-account (4-route link/copy family per docs/RUST_ROUTE_CLASSIFICATION.md). A worker was
   stopped mid-way; its UNREVIEWED, uncommitted files are in `.claude/worktrees/rust-bot-link-to-account`
   (`backend-rs/src/routes/bots/link_to_account.rs`, `parity/test_bot_link_to_account.py`, edit to `bots.rs`). Treat as a
   draft: review fully and run mutants, or restart the slice from scratch.
5. Then the rest of the queue below. Ssh to the host with the Tailscale IP 100.124.187.80 when `fedora.local` flaps.

**Lessons:** a worker's "interim / waiting on background work" notice can hide a finished worker (check its transcript and
processes); never run the smoke repeatedly against Coinbase-backed routes; the smoke token and activation health wait were
too short (fixed in 0.9.82); the host's network is a 5G hotspot and multi-minute outages are normal.

### Status scoreboard (Claude updates this and quotes it in every status report; Louis asked for MCP to be included, 2026-12-14)

| Track | Status (2026-12-14 09:45) | Next |
|---|---|---|
| Rust conversion | rust-0.9.86 live, 324 of 415 routes on Rust | Slice 3 (report goal/schedule unpin), cross-owner sync |
| v5 as trunk | Decided (Option A, first release `v5.0.0`); NOT started; the runbook is on top of docs/HANDOFF.md | cut release commit, fast-forward main, tag, `zgctl deploy` |
| Portfolio latency (DeFi account, 10 to 38 s) | Built, reviewed, my 5 mutants killed, merged into feature/v5 (cache + single-flight + stale-while-revalidate + price miss cache + timing log); rides in v5.0.0 | measure real latency from the new log after deploy; then P2 parallel balance reads, P4 timeouts |
| MCP access + user API keys (Louis) | MCP P1 (read-only server, 25 tools, 562 tests) BUILT and merged, not connected. Next: API-key system (needs v5.0.0), `mcp` suite in select_tests/CI. API keys are the foundation (decision 10:00); MCP P2 rides on them. Designed in phases (docs/DECISIONS.md 2026-12-14 09:30). Phase 1 read-only stdio server is independent of server releases and is the NEXT worker slot after the portfolio cache. | P1 read-only; P2 scoped tokens (needs v5.0.0); P3 write toggles; P4 remote |
| Prod health | all services active, both domains 200, stream at plateau | n/a |

### Priority queue (Claude's order, with reasons)

1. **Finish rust-0.9.82**: smoke, nginx route map, stream restart, benchmark merge. Until it lands, the three new routes
   stay on Python and the 30 s portfolio weakness stays live.
2. **Host reliability on a 5G hotspot.** The home network's router is a 5G hotspot, and it lost its upstream
   connection on 2026-12-13 from about 8:40 to 8:50 PM (confirmed by Louis; the host logs agree: internet lost first, then
   the hotspot's WiFi stopped answering at 20:47 and the host rejoined at 20:50). Ethernet would not have helped, so there
   is nothing to revisit on that. Treat multi-minute internet loss as normal operating conditions and design for it:
   (a) the backstop checks the public site every 7 minutes and tells Louis at once on a non-200 twice in a row;
   (b) the Rust web service should not delay listening on an S3 brand read (16 s without internet);
   (c) tooling must not false-fail on a slow or offline moment (done for activation); (d) confirm every service recovers
   on its own (stream warmup went from 1009 to 1350 of 1513 series ready in about 30 minutes with no intervention;
   cloudflared and Tailscale reconnected by themselves).
3. **Rust conversion, next slices.** Classify the ~84 remaining portable routes by risk and effort (read-only
   analysis), then port in small tested slices. Skip exchange-touching and trader-bound routes. Row-creating link
   routes (link-to-account, copy-to-account) after the read-only and update routes.
4. **Python account-2 portfolio latency** (10 to 38 s): investigate what is slow (DeFi price lookups suspected),
   fix in Python and keep Rust parity.
5. **Branch and PR hygiene.** Close the superseded dependabot PRs (v5 carries those bumps) with a comment; delete
   leftover old-history local branches; delete fix/installer-venv-selfref after confirming it is folded in.
6. **Make v5 the trunk.** Needs a plan for Python release tags once the host moves off the v3.70.22 checkout
   (queued Python changes: link-group cleanup, goal sync fix, container guard). Write the plan before touching tags.
7. **Windows/Nuitka CI**: deferred by Louis ("we'll circle back").
8. **Retroactive review of Codex's v5 commits** when Louis asks.
9. **MCP access to the app and user API keys** (Louis, 2026-12-14): MCP phases in the 09:30 entry, the API-key design in the 10:00 entry; report both in every status update.
