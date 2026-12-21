# Lens A2 — Cloudflare Config + Edge-Facing Code Hardening
## ZenithGrid / bigtruckincrypto.com — independent assessment, 2026-12-17
### Scope: software and Cloudflare configuration only. Read-only; nothing was changed.

Zones in play (all names terminate at one Cloudflare Tunnel → host nginx :80 → Python :8100 / Rust :8200):
`bigtruckincrypto.com`, `www.bigtruckincrypto.com`, `bigtruckincryptobot.com`, `www.bigtruckincryptobot.com` (Cloudflare DNS), and `tradebot.romerotechsolutions.com` (romerotechsolutions.com zone).

Method: live `curl -sI` header captures of all public hostnames and paths, DNS-over-HTTPS queries against cloudflare-dns.com (the sandbox's local `dig` is intercepted and was discarded), and repo review (`deployment/rust/nginx-zenithgrid-fedora.conf`, `backend/app/main.py`, `backend/app/config.py`, `docs/DEPLOYMENT.md`, `SECURITY.md`).

Already good (verified, no action): CSP is enforced (not report-only) with `frame-ancestors 'none'`; HSTS is present on every hostname; FastAPI docs/OpenAPI are disabled in code (`docs_url=None, openapi_url=None`) — the 200s at `/api/docs`, `/api/openapi.json`, `/.git/HEAD` are the SPA's index.html fallback, not exposures; nginx listens on loopback only, with an explicit in-code rationale that a wider bind would let callers forge `CF-Connecting-IP` past every per-IP rate limit; the app has its own intrusion-detector and public-endpoint rate-limit middleware keyed on a CF-Connecting-IP-aware resolver; the CORS config validator refuses a `*` origin in production; HTML and API responses are `cf-cache-status: DYNAMIC` (not edge-cached); no server-version banners leak.

---

## PART 1 — VERIFIED findings

### V1. Plain HTTP serves the full site — no redirect to HTTPS
- **Evidence:** `curl -sI http://www.bigtruckincrypto.com` returns `200 OK` with the full page and security headers, no `Location` header, no 301/308. (Caveat: observed through this sandbox's egress proxy; the account-side setting below is the confirming check.)
- **Risk:** The client→Cloudflare leg can run in cleartext on a first visit or for any non-browser client; HSTS only protects browsers that have already visited over HTTPS. Session tokens and login credentials are exposed to any on-path network (hotel/truck-stop Wi-Fi — exactly where the owner often is).
- **Fix (Cloudflare):** SSL/TLS → Edge Certificates → **Always Use HTTPS = ON**, all three zones. Belt-and-braces: also enable **Automatic HTTPS Rewrites**.
- **Lockout risk:** LOW. All of Louis's real access is already HTTPS (HSTS has been served for months, so his browsers force it). No API client of record uses http://.
- **Effort:** S · **Impact:** Medium-High

### V2. Static/HTML responses are missing three security headers that API responses have
- **Evidence:** `GET /` and `GET /assets/*.js` carry only CSP, HSTS, Permissions-Policy. `HEAD /api/health` additionally carries `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `X-Content-Type-Options: nosniff`. Cause is visible in the repo: the FastAPI `SecurityHeadersMiddleware` (`backend/app/main.py`) sets all of them, but the production nginx template (`deployment/rust/nginx-zenithgrid-fedora.conf`) sets only CSP/HSTS/Permissions-Policy — and because nginx drops server-level `add_header` in any location that sets its own, each location block repeats the same incomplete trio.
- **Risk:** Defense-in-depth gaps on the HTML surface: no `nosniff` (MIME-sniffing on any user-influenced file served as static), referrer leakage of full URLs (the app puts WebSocket auth tokens in query strings — see V8 — so a lax referrer policy on pages matters more here than usual), and framing protection that rests solely on CSP `frame-ancestors` (fine for modern browsers, absent for anything that ignores CSP).
- **Fix (code, in repo):** Add the three headers alongside the existing trio in the server block **and** in every location block that repeats `add_header` (`/assets/`, `= /index.html`, `/`) of `deployment/rust/nginx-zenithgrid-fedora.conf`, then redeploy the conf. Prefer this over a Cloudflare Transform Rule: the repo file is versioned and survives account changes; a Transform Rule is invisible to anyone reading the repo.
- **Lockout risk:** NONE. Headers only.
- **Effort:** S · **Impact:** Medium

### V3. The two trading domains have no DMARC, no SPF, and no zone anywhere has CAA
- **Evidence (DoH):** `_dmarc.bigtruckincrypto.com` → NXDOMAIN; `_dmarc.bigtruckincryptobot.com` → NXDOMAIN; apex TXT on bigtruckincrypto.com → no SPF; CAA queries for bigtruckincrypto.com, bigtruckincryptobot.com, and romerotechsolutions.com all return no CAA records. Neither trading domain has MX records (they send no mail).
- **Risk:** Anyone can send mail claiming to be from @bigtruckincrypto.com / @bigtruckincryptobot.com and nothing in DNS tells receivers to reject it — a ready-made phishing costume aimed at the project's users, wearing the trading brand. Separately, with no CAA, *any* public CA may issue certificates for these domains; issuance control currently rests entirely on DNS control.
- **Fix (DNS config, both trading zones):**
  - TXT `@`: `v=spf1 -all`
  - TXT `_dmarc`: `v=DMARC1; p=reject; rua=mailto:info@romerotechsolutions.com`
  - MX `@`: `0 .` (null MX, RFC 7505 — declares "this domain never accepts mail")
  - CAA `@`: `0 issue "letsencrypt.org"`, `0 issue "pki.goog"`, `0 issue "ssl.com"`, `0 iodef "mailto:louis@romerotechsolutions.com"` (the three CAs Cloudflare Universal/Advanced SSL actually uses; confirm against the zone's current certificate issuer before saving — the live cert's issuer is visible in any browser).
- **Lockout risk:** NONE for the trading domains (they send and receive no mail; CAA never invalidates an existing certificate, it only gates new issuance). Do **not** copy the `p=reject`/SPF records onto romerotechsolutions.com — that domain sends real mail (see V4).
- **Effort:** S · **Impact:** Medium

### V4. romerotechsolutions.com DMARC is still at pct=25 — finish the progression, carefully
- **Evidence (DoH, AD-validated):** `v=DMARC1; p=quarantine; pct=25; rua=mailto:info@romerotechsolutions.com` — 75% of failing mail is exempt from the quarantine policy.
- **Risk:** Partial enforcement leaves most spoofed/misaligned mail deliverable; the brand that *does* send Louis's business mail is the least protected of the three.
- **Fix (DNS config):** Step 1: `pct=25` → `pct=100` (same `p=quarantine`). Step 2, after ~2 weeks of clean `rua` aggregate reports: `p=quarantine` → `p=reject`.
- **Lockout risk:** MEDIUM if rushed — this is Louis's business email domain (Zoho). If any legitimate sending source is misaligned (SPF/DKIM), `p=reject` will eat real mail. The pct step first, plus reading the aggregate reports before the policy step, is the safe order. Never skip straight to reject.
- **Effort:** S · **Impact:** Medium

### V5. HSTS is inconsistent across zones and lacks includeSubDomains everywhere
- **Evidence:** bigtruckincrypto.com / bigtruckincryptobot.com serve `strict-transport-security: max-age=31536000` (the nginx value). tradebot.romerotechsolutions.com serves `max-age=15552000` — Cloudflare's HSTS value (6 months), i.e. HSTS is enabled at the Cloudflare layer on the romerotechsolutions.com zone and supersedes the origin's header there. No response on any hostname includes `includeSubDomains` or `preload`.
- **Risk:** Subdomains not yet visited over HTTPS aren't HSTS-covered; the two policies drifting apart (1 year vs 6 months) is exactly the kind of inconsistency that hides a zone where HSTS is later turned off unnoticed.
- **Fix:** Standardize on `max-age=31536000; includeSubDomains` in both places that emit it: the nginx conf (code) and SSL/TLS → Edge Certificates → HSTS on the romerotechsolutions.com zone. Deliberately **skip `preload`** — submission is effectively irreversible and buys little here.
- **Lockout risk:** LOW-MEDIUM. `includeSubDomains` commits every subdomain to HTTPS-only. Every known subdomain is tunnel/HTTPS, but before enabling, inventory the zones for any plaintext-HTTP subdomain service; if one exists, it breaks. Do the inventory first, then flip.
- **Effort:** S · **Impact:** Low-Medium

### V6. DNSSEC appears unsigned on both trading domains
- **Evidence (DoH):** DS query for bigtruckincrypto.com at the .com parent returns no DS record, and cloudflare-dns.com answers for the zone come back `AD=false` (unvalidated). By contrast, romerotechsolutions.com answers validate (`AD=true`). (Louis's standing note says "DNSSEC live" — that appears to be true of the RTS zone, not the trading zones.)
- **Risk:** Without a signed chain, DNS answers for the trading domains rely solely on registrar/registry account security; a DNS-layer hijack or cache-poisoning path isn't cryptographically excluded. Lower-probability than the items above because DNS is Cloudflare-hosted, but the fix is nearly free.
- **Fix (Cloudflare):** DNS → Settings → **DNSSEC = Enable** on bigtruckincrypto.com and bigtruckincryptobot.com. If the domains are registered at Cloudflare Registrar, the DS record publishes automatically; if registered elsewhere, add the DS at the registrar exactly as Cloudflare displays it.
- **Lockout risk:** MEDIUM if done carelessly — a wrong DS record makes the domain stop resolving for validating resolvers, i.e. total self-lockout until fixed at the registrar. Safe order: enable on ONE zone, wait for DS to appear, verify resolution (`dig +dnssec` / any public resolver) from off-network, then do the second zone. Never hand-edit DS values.
- **Effort:** S · **Impact:** Medium

### V7. CSP is good, with three cheap tightenings left
- **Evidence (live header):** `style-src 'self' 'unsafe-inline'`; `img-src 'self' data: blob: https:` (any HTTPS origin may supply images); no explicit `object-src`, `base-uri`, or `form-action` (they currently fall back to `default-src 'self'`, so this is explicitness, not a hole). `script-src` correctly has no `'unsafe-inline'`.
- **Risk:** Low today. The value is locking in the fallback-dependent directives before some future `default-src` edit silently loosens them, and narrowing `img-src` if the app only loads images from known hosts.
- **Fix (code, nginx conf):** Add `object-src 'none'; base-uri 'self'; form-action 'self'` to the CSP string in all four places it appears in `deployment/rust/nginx-zenithgrid-fedora.conf`. Trial any `img-src`/`style-src` narrowing as `Content-Security-Policy-Report-Only` first — the team already used that exact rollout pattern successfully (2026-09-28, per the conf's own comment).
- **Lockout risk:** NONE for the three explicit directives (they restate the current effective policy). Report-Only first for anything beyond them, so a miss can't break the app.
- **Effort:** S · **Impact:** Low

### V8. Duplicate Permissions-Policy header on API responses (config drift signal)
- **Evidence:** `HEAD /api/health` returns `permissions-policy:` **twice** with identical values. The repo contains exactly one setter (FastAPI middleware). Therefore the live host's nginx (`/etc/nginx/conf.d/zenithgrid.conf` on fedora) or another live layer adds a second copy that the repo template doesn't — i.e. live edge config has drifted from the repo template.
- **Risk:** The duplicate itself is harmless (identical, most-restrictive-wins). The drift is not: if the live nginx conf differs here, it may differ in places that matter (headers, locations), and anyone hardening "the config" from the repo would be editing a file that isn't quite what's running.
- **Fix (code/process):** Diff the live host conf against `deployment/rust/nginx-zenithgrid-fedora.conf`, reconcile to one source of truth in the repo, remove the duplicate setter. (Reading the live conf is host-side — coordinate with whoever holds the host lens; the fix itself is config/code.)
- **Lockout risk:** NONE (read-only diff; any conf change goes through `nginx -t` + reload as usual).
- **Effort:** S · **Impact:** Low

### V9. Five hostnames across three zones all serve the full trading application
- **Evidence:** bigtruckincryptobot.com and tradebot.romerotechsolutions.com return the same app, same CSP, same login surface as the canonical domain (live header captures; `server_name` in the nginx conf covers all five). Each hostname is an independent login/attack surface with its own cookies and its own zone settings to keep hardened (V5's HSTS drift is a direct symptom).
- **Risk:** Multiplied edge surface and per-zone config drift; user confusion about which domain is "real" is also a phishing aid.
- **Fix (Cloudflare + code, discuss first):** Cloudflare **Redirect Rules**: 301 `bigtruckincryptobot.com/*` and `www.bigtruckincryptobot.com/*` → `https://www.bigtruckincrypto.com/*`; same for `tradebot.romerotechsolutions.com` if it's no longer needed as a live entry point. Prerequisite code change: the CSP `connect-src` and any hard-coded `wss://` URLs for the retired names must be reviewed first — the current CSP explicitly whitelists WebSockets to all five names.
- **Lockout risk:** MEDIUM — this is the one item that can break Louis's own access if he has bookmarks, saved sessions, or clients pointed at a legacy name. Safe order: (1) ask/inventory which names Louis actually uses, (2) update CSP/code, (3) redirect ONE legacy name, (4) live a week, (5) redirect the rest. Reversal is instant (delete the rule), so a mistake is recoverable — but don't do it unannounced.
- **Effort:** M · **Impact:** Medium

### V10. WebSocket auth tokens travel in the URL query string
- **Evidence:** The production nginx conf's own comment: "WebSocket auth is carried in the query string; never persist tokens in access logs" (nginx access_log is correctly off for `/ws`).
- **Risk (edge slice only):** Full URLs — including the token-bearing query — can be captured anywhere URLs are logged at the edge: Cloudflare WAF event logs, Logpush if ever enabled, analytics. The origin side is handled; the edge side is an account setting, not a code one.
- **Fix:** (a) Account-side: confirm no Logpush job or WAF logging configuration retains query strings for this zone (see A6). (b) The durable fix is code (move WS auth to a header/subprotocol or a short-lived ticket) — flagged here for the app-lens owner; not an edge change.
- **Lockout risk:** NONE for the logging check.
- **Effort:** S (check) · **Impact:** Low

---

## PART 2 — NEEDS ACCOUNT-SIDE VERIFICATION
No Cloudflare API token was available to this review, so the following dashboard settings could not be read. Each names the exact setting to check and the recommended end state.

### A1. WAF managed rules — status unknown
- **Check:** Security → WAF → Managed rules, per zone: is the **Cloudflare Managed Ruleset** deployed? Is the **OWASP Core Ruleset** deployed, and at what paranoia/score threshold?
- **Recommend:** Deploy both, in **Log** mode for ~1 week first, review false positives against Louis's own usage, then switch to Block. The app is a single-user trading UI; its traffic patterns are narrow, so managed rules should be quiet.
- **Lockout risk:** MEDIUM if deployed straight to Block (a rule false-positive on a trading POST would be bad mid-session). Log-first ordering removes nearly all of it. Rollback is one toggle.
- **Effort:** S · **Impact:** High (this is the single biggest unverified gap — the app currently may have *no* managed WAF coverage in front of its auth and trading endpoints)

### A2. Rate-limiting rules — none verifiable from outside
- **Check:** Security → WAF → Rate limiting rules, per zone: does any rule exist?
- **Recommend:** (1) `POST` to `/api/auth/*`: threshold ~10 requests/minute per IP, action Block for 10 minutes. (2) A broad backstop on `/api/*`: e.g. 600 requests/minute per IP, action Block 1 minute — far above single-user SPA traffic, far below abuse. These complement, not replace, the app-side limiters (which are CF-Connecting-IP-aware per the architecture docs).
- **Lockout risk:** LOW if thresholds stay as above. Do **not** add country/ASN-based blocks — Louis's access IP changes as he travels; an IP-threshold rule follows him naturally, a geography rule can lock him out. One caution: if he ever shares an egress IP with the host itself (home network), his own browser and the server are the same IP — thresholds are sized so normal use never approaches them.
- **Effort:** S · **Impact:** High for credential-stuffing resistance on the auth surface

### A3. Bot management — check state before touching anything
- **Check:** Security → Bots: **Bot Fight Mode** (free zones) on/off; if the plan allows, Super Bot Fight Mode categories; "Block AI bots" / AI Labyrinth-type toggles.
- **Recommend:** Bot Fight Mode ON is low-risk for a browser-only app. **Do NOT enable "Block AI bots"** — Louis's own workflow includes AI agents browsing/verifying this very site; that toggle can break his own tooling's access. Treat that as a lockout-adjacent setting.
- **Lockout risk:** MEDIUM (the AI-bot toggle specifically). Bot Fight Mode itself: LOW.
- **Effort:** S · **Impact:** Medium

### A4. Cache configuration — an edge TTL override exists; make the API bypass explicit
- **Evidence driving this:** Origin serves `/assets/` with `Cache-Control: public, max-age=300` (repo conf, deliberately short after a 2026-12-14 poisoning incident), but the edge served the JS bundle with `max-age=14400` — so *some* Cloudflare cache setting (Browser Cache TTL or a Cache Rule) is overriding origin TTLs. HTML and `/api/health` are DYNAMIC today, which is correct.
- **Check:** Caching → Cache Rules and any legacy Page Rules: list every rule; confirm none applies "Cache Everything" to `/api/*`, `/ws`, or cookie/Authorization-bearing paths.
- **Recommend:** Add an explicit Cache Rule, evaluated first: *If* hostname is any of the five AND URI path starts with `/api/` → **Bypass cache**. Keep the asset TTL override (hashed filenames make it safe) but write it down in the repo docs so the 300-vs-14400 difference stops looking like drift.
- **Lockout risk:** NONE. A bypass rule can only make responses fresher.
- **Effort:** S · **Impact:** Medium (preventive — the failure mode it forecloses, an authenticated API response cached at the edge and served to another client, is severe; probability today appears low)

### A5. TLS settings — floor looks right; check 0-RTT and mode
- **Evidence:** TLS 1.0 and TLS 1.1 handshake attempts against the live site both failed (connection error, no HTTP response) — consistent with a **Minimum TLS Version of 1.2**. This is "verified as served" through this sandbox's proxy path; confirm in the dashboard.
- **Check:** SSL/TLS → Overview (encryption mode — for tunnel ingress this is not the operative path, but confirm no DNS-only A/AAAA records exist that bypass the tunnel entirely; any grey-cloud record is a direct-to-origin hole); SSL/TLS → Edge Certificates: Minimum TLS Version = 1.2; TLS 1.3 = ON; **0-RTT Connection Resumption = ?**
- **Recommend:** 0-RTT **OFF**. 0-RTT makes early requests replayable; on an app whose POSTs move money, replay resistance beats a few milliseconds. Also confirm **WebSockets = ON** under Network (the app depends on `wss://`; if anyone "hardens" this off, the app breaks — flag it as do-not-touch).
- **Lockout risk:** LOW for the 0-RTT change (clients fall back to full handshakes transparently). HIGH if WebSockets were ever disabled — listed here precisely so nobody does it as a hardening step.
- **Effort:** S · **Impact:** Medium

### A6. Cloudflare Access in front of the app — possible, optional, handle with care
- **Evidence:** The site loads publicly to the app's own login (no Access challenge observed). The app has real auth (JWT + TOTP), so Access would be a second, independent gate.
- **Recommend (optional):** A self-hosted Access application covering the five hostnames, policy = Allow only Louis's identity-provider email, session duration long (30 days) to match his existing device-trust pattern.
- **Lockout risk:** **HIGH if done casually** — this is the single most lockout-prone item in this report. Safe rollout order, non-negotiable: (1) confirm the Tailscale/SSH path to the host works *without* Cloudflare (it bypasses Access entirely — nginx is reachable on the host itself), so a broken Access policy can always be removed; (2) build the Access app on a throwaway test hostname first and sign in as Louis; (3) use an IdP he controls with his own MFA (email OTP at minimum); (4) apply to ONE real hostname, verify from his phone on cellular (off-home-network); (5) then extend. Never apply to all five at once, never while he is on the road without host access.
- **Honest value note:** Medium. It meaningfully shrinks the internet-facing auth surface, but it also adds a second system that can lock the owner out of a money-moving app. Worth doing only with the rollout above; reasonable to defer.
- **Effort:** M · **Impact:** Medium

### A7. Tunnel configuration — shape is documented; verify the token and ingress from the account side
- **Evidence (repo/docs):** The tunnel is a `cloudflared` user unit publishing exactly one service — host nginx on loopback :80 — for the five hostnames (`docs/DEPLOYMENT.md`, `CLAUDE.md`). No tunnel config file (ingress YAML) is in the repo; credentials live on the host/Mac only. Public repo history was rewritten 2026-12-05 specifically to purge the tunnel ID and other infra identifiers (CHANGELOG).
- **Check:** Zero Trust → Networks → Tunnels → (this tunnel): is it a **remotely-managed (token-based)** tunnel or locally-managed config? How many connectors/replicas? Any published routes beyond the five HTTP hostnames (e.g. a stray `ssh:` or `tcp:` ingress, a catch-all to another localhost port)? Also: DNS → confirm all five names are **proxied (orange-cloud) CNAMEs** to the tunnel target, with no additional A/AAAA records in any of the three zones pointing at the home IP or anywhere else.
- **Recommend:** Ingress should contain exactly the five hostnames → `http://localhost:80` and the default `http_status:404` catch-all, nothing else. If the tunnel is token-based, treat the tunnel token as a credential: it should exist only where the docs say it does; rotate it if it has ever been pasted anywhere else. A locally-managed config file on the host is the tighter posture (dashboard compromise alone can't re-point ingress), but switching modes is a host change — hand to the host lens with this note.
- **Lockout risk:** LOW for verification (read-only). Changing tunnel mode or rotating the token: MEDIUM — do it with host access in hand, one connector at a time, never remotely while traveling.
- **Effort:** S (verify) · **Impact:** Medium-High if a stray ingress or record is found; Low if all is as documented

### A8. Cloudflare API token scope (the one on the operator Mac)
- **Evidence (docs):** A `CF_API_TOKEN` exists at `~/.config/cloudflared/api-token.env` on the Mac, mode 600, never committed (docs/DEPLOYMENT.md). Its *scope* is not recorded anywhere.
- **Check:** My Profile → API Tokens (or the account token list): what permissions and zone resources does it carry?
- **Recommend:** It should be a custom token limited to the three zones with only the permissions the deploy/DNS workflows actually use (Zone: DNS Edit, Zone: Zone Settings Read/Edit at most). If it is a Global API Key or an all-zones token, replace it with a scoped one and revoke the old. Anything holding this token holds the DNS for the trading domains.
- **Lockout risk:** LOW — create the new scoped token, verify a deploy/DNS read works, *then* revoke the old one. Never revoke first.
- **Effort:** S · **Impact:** Medium

---

## Suggested order of operations (all items)
1. **Today, zero-risk:** V1 (Always Use HTTPS), V3 (trading-domain DNS records), A4 bypass-cache rule, A2 rate-limit rules, A1 WAF in Log mode.
2. **This week, small code/config changes:** V2 (nginx headers), V7 (CSP explicit directives), V8 (conf drift reconciliation), V5 (HSTS standardization, after subdomain inventory).
3. **Deliberate, one-at-a-time:** V6 (DNSSEC, one zone at a time), V4 (DMARC pct→100 now, reject after report review), A1 WAF Log→Block after a clean week, A8 (token scoping), A3 (Bot Fight Mode only, never the AI-bot toggle).
4. **Discuss first / optional:** V9 (legacy hostname redirects), A6 (Cloudflare Access, only with the full safe-rollout sequence).

*Prepared independently for the security-hardening committee. All "verified" items rest on live responses or repo files cited inline; everything account-side is marked as such with the exact setting to check.*
