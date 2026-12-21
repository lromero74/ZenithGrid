# ZenithGrid Security Hardening — Master Plan

Committee synthesis, Dec 17, 2026. Three independent lenses, compared and deduped:
- Lens A2: Cloudflare config + edge-facing code (lens-a2-cloudflare-edge.md)
- Lens B: application, secrets & supply chain (lens-b-app-supplychain.md)
- Lens C: agent / tool-wielder surface (lens-c-agent-surface.md)

Scope per Louis: strictly software — code mitigations and Cloudflare configuration.
No host/network/hardware items. Nothing in this plan is implemented yet; it is
presented for Louis's approval, tier by tier.

Baseline (verified by the committee): the app layer is unusually strong for a solo
project — bcrypt with timing equalization, Fernet-encrypted credentials and TOTP
secrets, rate-limited auth, an exemplary SSRF defense on article fetching,
SHA-pinned CI actions, live CSP/HSTS. The exposure concentrates in key scope,
browser token storage, edge config gaps, and a few unverified account settings.

---

## Tier 0 — Louis-only verifications (keyboard, ~30 minutes total)
These cannot be checked by any agent; the tokens lack the scopes.

1. **Coinbase key scope** (B-1 + C-1). In the Coinbase portal, confirm every key
   ZenithGrid uses is View+Trade only, transfers/withdrawals DISABLED, and
   IP-allowlisted to fedora. Rotate anything broader. This is the single
   highest-impact item in the plan: the code provably contains no withdrawal
   paths, but only the portal can prove the keys' scope.
2. **GitHub repo security settings** (B-3). Repo is PUBLIC. SECURITY.md claims
   secret scanning + push protection are on; ci.yml's own comment contradicts it.
   In Settings → Code security: confirm both are enabled (free for public repos),
   and confirm main requires PR + green CI. Fix whichever doc is wrong.
3. **Cloudflare dashboard checks** (A2 A1/A2/A3/A5/A7/A8). Per zone: WAF managed
   rules status; rate-limiting rules; Bot settings; TLS minimum/1.3/0-RTT state;
   tunnel ingress list (exactly five hostnames → localhost:80, nothing else);
   CF API token scope on the Mac (replace if Global/all-zones; create scoped
   replacement FIRST, verify, then revoke). No changes in this pass, just answers.

## Tier 1 — Zero/low lockout risk, do first (Lapis, gated PRs + CF toggles)
1. **Always Use HTTPS = ON** on all three Cloudflare zones + Automatic HTTPS
   Rewrites (A2-V1). Plain HTTP currently serves the full site; Louis's road
   Wi-Fi is exactly the threat. His access is already HTTPS. Lockout: LOW.
2. **Trading-domain mail/DNS records** (A2-V3): SPF `v=spf1 -all`, DMARC
   `p=reject` with rua to RTS, null MX, CAA restricted (confirm cert issuer
   first). These domains send no mail; spoofing them should be impossible.
   Lockout: NONE.
3. **Explicit Cloudflare cache-bypass rule for /api/** on all five hostnames
   (A2-A4), and document the asset-TTL edge override in the repo. Lockout: NONE.
4. **Cloudflare rate-limit rules** (A2-A2): POST /api/auth/* ~10/min/IP, block
   10 min; /api/* backstop ~600/min/IP. No country/ASN blocks (Louis travels).
   Lockout: LOW.
5. **WAF managed rulesets in Log mode** for ~1 week (A2-A1), then review false
   positives before any Block decision. Lockout: LOW in Log mode.
6. **0-RTT OFF** (A2-A5). Replayable early requests are a bad trade on an app
   whose POSTs move money. WebSockets stay ON (explicit do-not-touch).
   Lockout: LOW.
7. **Header parity in the nginx template** (A2-V2): add X-Frame-Options,
   Referrer-Policy, X-Content-Type-Options to the static/HTML locations in
   deployment/rust/nginx-zenithgrid-fedora.conf so the site serves the same
   headers the API already does. Code/config, versioned. Lockout: NONE.
8. **CSP explicit directives** (A2-V7): add `object-src 'none'; base-uri 'self';
   form-action 'self'` to the four CSP strings (restates today's effective
   policy). Any narrowing of img-src/style-src goes Report-Only first.
   Lockout: NONE.
9. **Reconcile live nginx conf vs repo template** (A2-V8): a duplicated
   Permissions-Policy header proves the live conf has drifted from the repo.
   Diff, reconcile to one source of truth. Lockout: NONE.
10. **`ENVIRONMENT=production` in prod .env** (B-4), first-boot tested on the
    paper path. Today prod runs as "development," so the production-only
    validators (default-secret and wildcard-CORS rejection) are inert; current
    values are verified safe, but the guardrails should be live. Lockout: NONE
    with the test-first order.
11. **Prune .env.bak\* sprawl** (B-5): 8+ full-secret backup copies sit beside
    the live .env (permissions are correct at 600). Keep at most one, stored in
    the vault. Lockout: NONE.
12. **SHA256SUMS published with every installer release** (B-7, first half).
    Installers are unsigned today and the release notes teach SmartScreen /
    Gatekeeper bypass — checksums are the cheap half of the fix. Lockout: NONE.

## Tier 2 — Code projects (Lapis, TDD + gated PRs, ride release trains)
1. **Exchange-key scope self-check at trader startup** (C-1): the trader verifies
   its Coinbase key cannot withdraw and halts + alerts if it can. Converts
   Tier 0 item 1 from a one-time check into a permanent invariant.
2. **Trading kill-switch + velocity limits** (C-2): persisted halt flag checked
   before every order (UI + env var), max order size, max daily notional, max
   orders/minute, and a dead-man's switch on stale market data. The Dec 17
   shadow stall proved automation can degrade silently for hours; in the order
   path that silence is expensive.
3. **Move refresh + device-trust tokens to httpOnly Secure SameSite cookies**
   (B-2): access and 7-day refresh tokens currently live in localStorage; one
   XSS is a persistent full takeover of a live-money account. Mitigants are
   real (no raw-HTML rendering, strict CSP) but the storage is the risk.
   Access token moves to memory. This is the biggest code project in the plan.
4. **Refresh-token reuse detection** (B-9): revoke the presented JTI at
   rotation; reuse of a revoked refresh token kills the session family. Today a
   stolen refresh token works in parallel for up to 7 days, silently.
5. **WebSocket auth out of the URL** (B-10 + A2-V10): single-use WS ticket or
   Sec-WebSocket-Protocol auth instead of `?token=`. Origin access log is
   already off for /ws; edge logging is the residual.
6. **Append-only audit log** (C-6) for logins, TOTP events, API-key changes,
   bot create/start/stop, sync operations, manual trades, deploys. The shadow
   stall was diagnosable because journals existed; the money path deserves the
   same.
7. **Agent-token risk reduction** (B-6 + C-4): the muse-cloud-agent PAT is a
   year-long, 4-repo master key with Actions+Secrets write on a public repo.
   Shorten to ~90 days with a renewal reminder, drop unused scopes, evaluate
   per-repo tokens or a GitHub App. PR-only-to-main enforced by branch
   protection (Tier 0 item 2 makes this system-enforced, not prose).
8. **Dependency hygiene** (B-8): add .github/dependabot.yml, pip-audit /
   npm audit jobs in CI, pin the remaining unpinned requirements (27 of 44
   pinned today). Merge PR #77 (vite 7.3.8) as the first exercise of the flow.
9. **JWT key separation + rotation runbook** (B-11): one HS256 secret signs all
   token types; rotation means global logout, so it never happens. Separate
   the calibration-token key; write the rotation runbook.
10. **News-content AI fencing rule** (C-3, preventive): current ingestion is
    verified safe (server-side text extraction, no raw HTML). The rule for any
    future AI feature: feed content is data, never instructions, always fenced
    before reaching a prompt or tool call.

## Tier 3 — Deliberate / discuss first (one at a time, never on the road)
1. **DNSSEC for the trading zones** (A2-V6) — CORRECTION to our standing note:
   DNSSEC validates on romerotechsolutions.com but NOT on bigtruckincrypto.com
   or bigtruckincryptobot.com (no DS at the parent, AD=false). Enable in
   Cloudflare one zone at a time, verify resolution from off-network after
   each. A wrong DS stops resolution entirely, hence the care. Lockout: MEDIUM.
2. **RTS DMARC pct 25 → 100** (A2-V4), then p=reject only after ~2 weeks of
   clean rua reports. This is the live Zoho mail domain; do not rush, do not
   copy the trading-domain records here. Lockout: MEDIUM if rushed.
3. **WAF Log → Block** (A2-A1) after the Tier 1 log week reviews clean.
4. **Hostname consolidation** (A2-V9): five hostnames across three zones serve
   the full trading app. 301 the legacy names to the canonical domain only
   after a code inventory of hard-coded names (CSP connect-src, wss URLs),
   one name at a time. Reversal is instant. Lockout: MEDIUM.
5. **HSTS includeSubDomains standardization** (A2-V5) after a subdomain
   inventory; skip preload deliberately.
6. **Cloudflare Access in front of the app** (A2-A6) — OPTIONAL, highest
   lockout risk in the plan. Only with the full safe rollout: Tailscale/SSH
   recovery path confirmed first, throwaway-hostname test, one real hostname,
   phone-on-cellular verification, then extend. Reasonable to defer entirely;
   the app's own JWT+TOTP remains the gate meanwhile.
7. **Installer signing** (B-7, second half): Authenticode + Apple notarization
   when budget allows.

## Explicitly NOT recommended
- "Block AI bots" in Cloudflare — would break Louis's own AI-agent verification
  workflows against his own site (A2-A3).
- Country/ASN blocking — Louis's IP changes as he travels (A2-A2).
- HSTS preload — effectively irreversible, low value here (A2-V5).
- Disabling WebSockets in Cloudflare Network settings — would break the app
  (A2-A5).
- Any Cloudflare change while Louis is on the road without host access in hand.

## Suggested order of execution
Tier 0 answers first (they change Tier 1/2 details), then Tier 1 in one
careful batch, Tier 2 as ordinary gated PRs riding release trains, Tier 3 one
item per sitting with Louis at a keyboard.

---

## Adversarial review (Dec 17, 2026)

Red-team pass over this plan and its three lenses, per Louis's directive that
the committee iron out disagreements itself and hand Lapis an execution list,
not a decision queue. Every Tier 1 and Tier 2 item was checked against the
repo (`canonical clone` @ `0c48fb54`), live response headers, and
the prod host (read-only, key names/permissions only — no secret values).

Settled facts applied, not re-opened: (1) Coinbase key scope is CLOSED —
Louis verified minimum-necessary permissions with Claude previously; items
premised on it being unverified are re-scoped to code-side checks only.
(2) DR keys living on host + backup drive is intentional redundancy.
(3) Scope is software/code + Cloudflare config only.

**The headline catch:** Tier 1 item 2 was written on a false premise and
would have broken production email. Details in its row below.

### Verdict table — Tier 1

| # | Item | Verdict | Evidence / reasoning |
|---|------|---------|----------------------|
| 1 | Always Use HTTPS, all zones | CONFIRM substance; execution KEYBOARD | Live check: `curl -sI http://www.bigtruckincrypto.com` returns 200 with the full page, no redirect — V1 is real. But no agent holds a Cloudflare API token (the only CF token known is on Louis's Mac, scope unverified), so "Lapis flips the toggle" is not executable today; this and every other CF-dashboard item below is KEYBOARD until a scoped token is provisioned to the agent environment. Caution the plan missed: the romerotechsolutions.com zone also carries Louis's business site — zone-wide toggles are not ZenithGrid-only there. |
| 2 | Trading-domain SPF `-all` / DMARC `p=reject` / null MX / CAA | **REJECT as written** | A2's premise "these domains send no mail" is false. They *receive* no mail (no MX — verified), but prod `SES_SENDER_EMAIL` is an @bigtruckincrypto.com address: the app SENDS password-reset / verification / sharing mail from the trading domain via SES. `v=spf1 -all` + `p=reject` would make that mail fail SPF/DMARC and be rejected — a self-inflicted outage of account recovery. Re-scope: SPF `v=spf1 include:amazonses.com -all`; DMARC starts at `p=none` with rua, stepping to quarantine/reject only after reports prove SES DKIM+SPF alignment; null MX deferred (no benefit worth the edge cases); CAA only after the live cert issuer is confirmed — a CAA that omits the real issuer doesn't break today's cert, it breaks the *renewal*, i.e. a delayed lockout. Apply the same sender-check to bigtruckincryptobot.com before touching it. Execution KEYBOARD (CF DNS). |
| 3 | CF cache-bypass for /api/* | CONFIRM; execution KEYBOARD | Sound and preventive. Add `/ws` to the same rule (harmless, closes the question). Only executable via dashboard today (see #1). |
| 4 | CF rate-limit rules | CONFIRM, impact DOWNGRADED High→Medium | The app already rate-limits every auth endpoint individually and runs a CF-Connecting-IP-aware intrusion detector (Lens B verified-good list). The CF rule is defense-in-depth, not a missing wall. Thresholds as written are safe for Louis's travel pattern. Execution KEYBOARD. |
| 5 | WAF managed rules in Log mode | CONFIRM; execution KEYBOARD | Log-first ordering is exactly right and un-locks the risk. Impact is genuinely unknown until the dashboard is read — this is a verification before it is a fix. Zone-wide on the RTS zone (see #1 caution). |
| 6 | 0-RTT OFF | CONFIRM; execution KEYBOARD | Correct trade for a money-moving app. The WebSockets do-not-touch note stands and is load-bearing. |
| 7 | nginx header parity (XFO / Referrer-Policy / nosniff on static) | CONFIRM | Verified live: `GET /` carries only CSP/HSTS/Permissions-Policy; `/api/health` additionally carries X-Frame-Options DENY etc. Cause confirmed in the template (4 location/server blocks repeat the incomplete trio; nginx add_header inheritance makes the per-block fix necessary). Agent-executable now. |
| 8 | CSP explicit directives | CONFIRM | Verified: exactly four CSP strings exist, all in the nginx template (none in main.py), and the live CSP lacks object-src/base-uri/form-action. The three directives restate the default-src fallback — except `object-src 'none'`, which is a genuine tightening, and the app loads no plugins, so nothing breaks. Agent-executable now, same PR as #7. |
| 9 | Reconcile live nginx vs repo template ("duplicate header proves drift") | **REJECT as framed** | The duplicate Permissions-Policy is real (verified live, twice on /api/health) but it does NOT prove drift. The repo template itself sets Permissions-Policy in 4 blocks AND the FastAPI middleware sets it; a proxied API response passes both setters by construction. A2's claim "the repo contains exactly one setter" is wrong. No drift conclusion, no standalone reconciliation project. Residual: a 5-minute dedupe (one setter per path) bundled into #7's PR; a live-vs-template diff may ride along opportunistically. |
| 10 | `ENVIRONMENT=production` in prod .env | CONFIRM | Verified on the host: prod .env has NO `ENVIRONMENT` key (57 keys listed, names only); `config.py:108` defaults to "development"; the production validators key off it (config.py:84-108, 284-292). Blast radius audited: exactly ONE non-validator production-gated behavior exists (`exit_provenance.py:35`, a role gate for provenance recording) plus the two validators; prod JWT secret is non-default and CORS has no wildcard (Lens B), so first production-mode boot should pass its own gates. Keep the plan's test-first order; the prod edit + restart rides a deploy window. |
| 11 | Prune .env.bak* sprawl | CONFIRM with count correction | Lens B's "8+" overstates the full-set copies: exactly **5** `.env.bak*` files sit beside the live .env (all mode 600, sizes 2,464–2,843 B vs the live file's 2,898 B — they are full copies), plus 3 sibling env backups (stream-execution ×2, banmonitor ×1). Fix stands; keep the single newest copy inside the existing DR backup set (Louis's settled host+drive redundancy), not an unspecified "vault." Agent-executable via host access. |
| 12 | SHA256SUMS with installer releases | CONFIRM | Verified: zero checksum/sha256 references in `build-installers.yml` or `build-binary.sh`; release notes do teach SmartScreen/Gatekeeper bypass. Cheap, no lockout vector. Agent-executable (workflow PR). |

### Verdict table — Tier 2

| # | Item | Verdict | Evidence / reasoning |
|---|------|---------|----------------------|
| 1 | Trader startup key-scope self-check (C-1) | DOWNGRADE → small residual | The invariant the plan asks for already exists and is fail-closed: `validate_key_scope()` (`services/exchange_service.py`) classifies a key via Coinbase's `/api/v3/brokerage/key_permissions` (can_transfer / can_trade) and gates account connect/update (`accounts_mutation_router.py:82`); probe failures resolve to "invalid," never "trade_only." With the portal question closed by Louis, the only genuine residual is that scope is probed at connect time only — a key broadened later at Coinbase would not be noticed. Residual item: periodic / trader-startup re-probe of already-connected live accounts, alert on change. Reuse the existing function; effort S. |
| 2 | Kill-switch + velocity limits (C-2) | DOWNGRADE → extend, don't build | A persisted kill switch already sits in the order path: `PropGuardClient` (exchange_clients/prop_guard.py) intercepts order methods with a persisted kill switch, daily + total drawdown limits, spread guard, and volatility sizing; `prop_guard_router.py` exposes manual_kill / reset_kill_switch. BUT it wraps prop-firm accounts only. Building a parallel system would violate ponytail and create two safety layers to keep in parity. Residual: extend a global halt flag + velocity caps (max order size, max daily notional, max orders/min) to non-prop live accounts reusing PropGuard machinery, plus the one genuinely missing piece — a stale-market-data dead-man's switch in the order path. |
| 3 | Refresh + device-trust tokens → httpOnly cookies | CONFIRM (biggest real code item) | Verified: `auth_access_token`, `auth_refresh_token`, AND the 30-day `auth_device_trust_token` (an MFA bypass) all live in localStorage (`frontend/src/contexts/AuthProvider.tsx`). Two amendments: (a) sequence AFTER item 4 — cookie storage without reuse detection preserves the parallel-use hole in a new container; (b) budget for dual-stack parity (backend-rs implements auth too, e.g. `routes/auth_ext.rs`) and release-train browser verification. Access token to memory per plan. CSRF exposure stays confined to the refresh/trust endpoints and is handled by SameSite + existing Origin checks. |
| 4 | Refresh-token reuse detection (B-9) | CONFIRM | Verified in `auth_routers/auth_core_router.py` `/refresh`: the presented token's revocation status is checked, but its JTI is never revoked at rotation and there is no reuse detection — a stolen refresh token works in parallel until expiry. Lens B understated the mitigants (sid session-validity check + `tokens_valid_after` bulk revocation both run in the same endpoint), so impact is Medium, not worse. Fix as written; do before/with item 3. |
| 5 | WebSocket auth out of the URL (B-10) | CONFIRM at Low | Verified: frontend opens `/ws?token=<JWT>` (gameSocket.ts:101, NotificationProvider.tsx). B-10's open question is now closed: the live nginx conf sets `access_log off` for /ws (line 53) — origin logging is handled; only hypothetical edge logging remains. Prefer the Sec-WebSocket-Protocol variant (no extra round trip); must land in both stacks or it becomes parity drift. |
| 6 | Append-only audit log (C-6) | DOWNGRADE → extend existing trail | The money path already has one: `services/realmoney_audit.py` writes JSON audit records and is wired into the buy/sell executors, panic-sell, rebalance monitor, perps executor, and position audit. The real gap is auth/admin events only: logins, TOTP events, API-key changes, bot create/start/stop, sync ops, deploys. Extend the existing pattern to those events. REJECT the hash-chained / tamper-evident embellishment in Lens C's stronger form — gold-plating for a single-user system; a rotating file + DB records suffice. |
| 7 | Agent PAT risk reduction (B-6/C-4) | CONFIRM risk; execution KEYBOARD | The token facts are as stated (4 repos, broad write scopes, ~Dec 2027 expiry). But regeneration happens in Louis's GitHub settings, and a botched rotation strands the whole agent fleet mid-work — so: Louis present, new token verified working BEFORE the old one is revoked (same discipline as A8). The branch-protection half is Tier 0 item 2 (KEYBOARD). Nothing else in this plan depends on it. |
| 8 | Dependency hygiene (B-8) | CONFIRM with two corrections | (a) "Merge PR #77 as the first exercise" is already DONE — main's tip IS the #77 merge (`0c48fb54`); strike that clause. (b) Dependabot demonstrably already flows (the vite PR existed and merged), so the gap is breadth — a dependabot.yml covering pip + npm + github-actions on a weekly cadence — not absence. Pinning verified exactly: 27 of 44 requirements pinned. Caution the plan missed: the first pip-audit run WILL surface existing CVEs; land the audit jobs report-only (non-blocking) first or they will jam release trains. |
| 9 | JWT key separation + rotation runbook (B-11) | CONFIRM at Low | Verified: one HS256 secret signs access/refresh/MFA/device-trust/calibration tokens; type claims are checked. Cheap blast-radius split + a runbook that makes rotation a procedure instead of an incident. Opportunistic, any train. |
| 10 | News-content AI fencing rule (C-3) | CONFIRM as documentation only | Verified: ingestion already reduces feeds to server-side-extracted text, there is no raw-HTML render path, and no AI feature consumes feed content today — Lens C item 3's sanitization asks are already handled by the existing pipeline. The fencing rule (feed content is data, never instructions, fenced before any prompt/tool) is the only new content. One paragraph in the repo docs; near-zero cost, preventive value real. |

### Tier 0 / Tier 3 dispositions

- **Tier 0 item 1 (Coinbase portal): CLOSED by Louis.** Removed from the
  plan. Its only descendant is the re-scoped Tier 2 item 1 above.
- **Tier 0 item 2 (GitHub security settings): KEYBOARD, stands.** The
  SECURITY.md vs ci.yml contradiction is real (both texts verified in-repo).
  The doc correction is agent work, but only after Louis reports the actual
  setting state — agents get 403/null on those endpoints (no Administration
  scope), which this review re-confirmed is a token-scope fact, not an error.
- **Tier 0 item 3 (CF dashboard checks): KEYBOARD, stands** — and it is the
  gate for every CF item in Tier 1 (items 1, 3, 4, 5, 6) plus A7 tunnel
  ingress and A8 token scope. Alternative that converts them to agent work:
  Louis provisions a scoped CF API token into the agent environment.
- **Tier 3:** DNSSEC (one zone at a time, KEYBOARD) CONFIRM as placed. RTS
  DMARC progression CONFIRM, with the Tier 1 item 2 lesson applied in
  reverse: inventory ALL senders on the RTS domain before any pct/policy
  step. WAF Log→Block stays conditional on a clean log week. Hostname
  consolidation DOWNGRADE in enthusiasm: the live CSP whitelists wss:// for
  all five names (verified), and which names Louis's own clients use is
  unknown — discuss-first is generous; treat as defer-by-default. HSTS
  includeSubDomains CONFIRM Tier 3 (the tradebot value drift — 15552000
  CF-layer vs 31536000 nginx — is real and verified in A2's captures).
  Cloudflare Access CONFIRM optional/defer — the plan's highest lockout
  risk, unchanged. Installer signing CONFIRM budget-gated.

### What the lenses missed

- **M-1 (the big one):** Lens A2 inferred "sends no mail" from "has no MX."
  Sending and receiving are different directions; the trading domain is a
  live SES sender. Caught only by reading prod config. Any future DNS work
  on any zone starts with a sender inventory, not an MX lookup.
- **M-2: Dual-stack parity was priced by nobody.** Auth-touching items
  (Tier 2 #3, #4, #5) must land in the Python AND Rust stacks with parity
  tests, roughly doubling their effort lines.
- **M-3: Zone-wide blast radius.** CF toggles on the romerotechsolutions.com
  zone affect Louis's business website, not just the tradebot hostname.
  Where a feature supports hostname scoping, scope it; where it doesn't
  (WAF, Always Use HTTPS), the RTS site is part of the test plan.
- **M-4: The plan assumed agent CF access that does not exist.** "Lapis,
  gated PRs + CF toggles" is only half executable: PRs yes, toggles no.
  Every CF item is KEYBOARD until a scoped token is provisioned (M-4 is why
  the execution list below splits the way it does).
- **M-5 (credit where due):** Lens C item 7's MFA step-up for sensitive
  actions was dropped in synthesis — verified already implemented
  (`verify_mfa` in accounts_mutation_router.py, incl. the credential-change
  path). Recorded so nobody rebuilds it.
- **M-6 (minor):** Lens C item 5's deploy-log ask is mostly covered by zgctl
  state + git history; only the tag-reachability check is new, and it folds
  into the existing zgctl guard family opportunistically.

### Lockout audit
No item on the consensus list below can lock Louis out. The lockout-capable
items all sit in the KEYBOARD/Tier 3 bucket with their mitigations attached:
CF Access (defer-by-default), DNSSEC (one zone, verify before the second),
CAA (issuer verified first — renewal lockout), PAT rotation
(verify-then-revoke, Louis present), hostname consolidation (deferred).
The plan's rule stands untouched: no Cloudflare change while Louis is on
the road without host access in hand.

### Consensus execution list
Agent-executable now, in order. All code items ride the standing gates
(fetch-first, ponytail full + review, TDD, zero failures/warnings, feature
branches, release trains for anything touching prod behavior):

1. **nginx header parity + CSP explicit directives + Permissions-Policy
   dedupe** (Tier 1 #7 + #8 + the surviving residue of #9) — one gated PR
   on the repo template, live conf updated through the normal path.
2. **SHA256SUMS in the installer workflow** (Tier 1 #12) — workflow PR.
3. **Dependency hygiene, corrected** (Tier 2 #8): dependabot.yml
   (pip/npm/github-actions, weekly), pip-audit + npm audit as
   report-only CI jobs, pin the remaining 17 requirements.
4. **Prune .env backups** (Tier 1 #11, corrected count): delete all but
   the newest full copy, kept inside the DR backup set; app untouched,
   verified by a health check after.
5. **`ENVIRONMENT=production`** (Tier 1 #10): paper-path first boot test,
   then prod .env edit + restart in a deploy window; watch the
   exit_provenance role gate and both config validators on first boot.
6. **Refresh-token reuse detection** (Tier 2 #4): revoke presented JTI at
   rotation; reuse of a revoked refresh JTI kills the session family.
   Both stacks.
7. **Key-scope re-probe for connected live accounts** (Tier 2 #1
   residual): periodic/startup `validate_key_scope()` sweep, alert on
   broadened scope. Reuses existing code.
8. **Global halt + velocity caps for non-prop live accounts** (Tier 2 #2
   residual), extending PropGuard, + stale-data dead-man's switch in the
   order path.
9. **Auth/admin audit events** (Tier 2 #6, re-scoped) into the existing
   realmoney_audit pattern: logins, TOTP events, API-key changes, bot
   lifecycle, sync ops, deploys.
10. **WebSocket auth via Sec-WebSocket-Protocol** (Tier 2 #5), both
    stacks, keeping the query-string path only as a temporary fallback.
11. **httpOnly cookie migration** (Tier 2 #3): refresh + device-trust to
    httpOnly Secure SameSite cookies, access token to memory. Largest
    project in the plan; lands after #6, on a release train, with
    browser verification.
12. **Opportunistic, any train:** JWT calibration-key separation +
    rotation runbook (Tier 2 #9); the news AI fencing paragraph in repo
    docs (Tier 2 #10); zgctl tag-reachability check (M-6).

**KEYBOARD list** (Louis, when stopped; none of it blocks the list above):
Tier 0 item 2 (GitHub security settings + then agents fix the wrong doc);
the CF dashboard batch (Tier 1 #1, #3, #4, #5, #6 + A7 tunnel ingress +
A8 token scope) — or provision a scoped CF API token to convert them;
Tier 1 #2 v2 (trading-domain DNS, re-scoped) after SES alignment shows in
DMARC reports; Tier 2 #7 (PAT shortening, verify-then-revoke, Louis
present); Tier 3 items one per sitting (DNSSEC, RTS DMARC steps, WAF
Block, HSTS standardization, hostname consolidation, CF Access if ever).
