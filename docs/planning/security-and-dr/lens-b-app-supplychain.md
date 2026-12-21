# Security Hardening Assessment — Lens B: Application, Secrets & Supply Chain

**Target:** ZenithGrid / bigtruckincrypto.com (repo `lromero74/ZenithGrid`, fedora host)
**Date:** 2026-12-17 · **Method:** read-only inspection of repo, CI config, and host metadata. No changes made. No secret values printed — existence, location class, permissions, and length only.
**Independence note:** prepared independently for Louis's security committee; no coordination with other lenses.

## Overall read

The application layer is unusually well-built for a solo project: bcrypt with timing equalization, encrypted-at-rest credentials and TOTP secrets, rate-limited auth endpoints, a genuinely strong SSRF defense on article fetching, SHA-pinned CI actions with least-privilege workflow tokens, and live CSP/HSTS verified on the production site. The real exposure is concentrated in three places: (1) what the trading credentials can actually do at Coinbase is unverified, (2) browser-side session tokens live in localStorage where any XSS is a full account takeover, and (3) the supply-chain/distribution side — a public repo with uncertain push protection, no dependency-vulnerability scanning, unsigned installers, and a long-lived broad GitHub PAT as the agent fleet's master key.

---

## Prioritized hardening list

### HIGH

**B-1. Verify the Coinbase credentials cannot move funds off-platform.**
- Evidence (verified): the codebase contains **no withdrawal-initiation paths** for Coinbase — `coinbase_api/transaction_api.py` and adapters only *read* deposit/withdrawal history. Production `backend/.env` holds a live CDP credential pair (`COINBASE_CDP_KEY_NAME` len 95, `COINBASE_CDP_PRIVATE_KEY` len 198); the legacy `COINBASE_API_KEY`/`COINBASE_API_SECRET` env entries are empty (len 0) — per-account keys instead live Fernet-encrypted in the DB. **Could not verify:** the actual permission scope of the CDP key or any per-account keys at Coinbase (portal-only fact), or whether IP allowlisting is set.
- Risk: code restraint doesn't bind the key. If any live key carries Coinbase's *transfer* scope, a host or app compromise becomes a fund drain, not just bad trades.
- Fix: in the Coinbase portal, confirm every live key is View+Trade only with transfer/withdraw disabled, and set the IP allowlist to fedora's egress. Rotate any key whose scope is broader. Record the verified scope in the runbook.
- Effort: S (verify) · Impact: **High**

**B-2. Get session tokens out of localStorage.**
- Evidence (verified): `frontend/src/contexts/AuthContext` stores `auth_access_token` and `auth_refresh_token` in `localStorage`; a 30-day device-trust JWT (MFA bypass) also exists (`helpers.py: create_device_trust_token`). No `set_cookie`/httpOnly usage anywhere in the backend. Any script execution in the page reads all of it — a 7-day refresh token plus a 30-day MFA bypass.
- Mitigants (verified): zero `dangerouslySetInnerHTML`/`innerHTML` sinks in the frontend; article content is extracted server-side to text/markdown (trafilatura), never rendered as raw HTML; live CSP has `script-src 'self'`.
- Risk: the XSS bar is currently high, but the *payoff* of any single XSS (or a compromised npm dependency executing in-page) is total, persistent account takeover of a live-money trading account.
- Fix: move refresh + device-trust tokens to httpOnly, Secure, SameSite cookies; keep the 30-min access token in memory only. If that's too big a change now, shorten refresh lifetime and add B-8 first.
- Effort: M/L · Impact: **High**

**B-3. Reconcile and actually confirm GitHub secret scanning + push protection and main-branch protection.**
- Evidence (verified): the repo is **public**. `SECURITY.md` states "Automated secret scanning and push protection are enabled," but `ci.yml` describes its gitleaks job as a "Free stand-in for push protection (secret scanning needs paid billing)" — the two contradict, and for a public repo these GitHub features are free. **Could not verify:** actual status — the agent PAT gets `security_and_analysis: null` and **403** on `branches/main/protection` (no Administration scope). Rulesets API shows only `protect-release-tags`. The PR #71 baseline classified 17 historical gitleaks findings as non-live — good triage, but that was luck of what got committed, not a guarantee.
- Risk: on a public repo, one committed live key is world-readable the second it lands; CI gitleaks catches it minutes later, after clones/forks may already have it. Push protection is the only control that stops it *before* the push.
- Fix: Louis (repo admin) opens Settings → Code security: enable secret scanning + push protection, confirm main requires PR + green CI, and correct whichever of SECURITY.md / ci.yml is wrong.
- Effort: S · Impact: **High**

### MEDIUM

**B-4. Production runs with `environment` defaulting to "development."**
- Evidence (verified): prod `backend/.env` key list contains **no `ENVIRONMENT`** entry; `config.py` defaults `environment = "development"`. The config-layer production validators (reject default JWT secret, reject wildcard CORS with credentials) key off `environment == "production"`, so they are inert in prod. Mitigants (verified): `main.py` hard-fails at startup if the JWT secret is the default, the prod JWT secret is non-default (43 chars, differs from the repo default), and prod `CORS_ORIGINS` contains no wildcard.
- Risk: guardrails the code thinks it has are off; any *future* environment-gated check silently won't fire either.
- Fix: set `ENVIRONMENT=production` in prod `.env`, restart, and audit other environment-gated behavior for surprises on first real production-mode boot (test on the paper path first).
- Effort: S · Impact: Medium

**B-5. Production secrets sprawl on the host.**
- Evidence (verified): `~/ZenithGrid/backend/` holds at least **8 `.env.bak*` copies** of the full production secret set alongside the live `.env` (all mode 600 — permissions are right). The single live `.env` also concentrates unrelated third-party credentials: AWS access key, Cloudflare API token, Anthropic/Gemini/Grok keys, SES, Giphy, plus the CDP trading key and the Fernet `ENCRYPTION_KEY` that decrypts the DB credential store.
- Risk: every backup copy is another full set of keys for any backup/rsync/exfil path to sweep up; one file read yields every service the project uses.
- Fix: prune `.env.bak*` to at most one, stored encrypted or in the vault rather than beside the live file; split per-service env files (web vs trader vs stream) so each process only holds the keys it uses.
- Effort: S/M · Impact: Medium

**B-6. The agent GitHub PAT is a long-lived master key.**
- Evidence (from Louis's brief; consistent with API behavior observed): fine-grained PAT "muse-cloud-agent" covers 4 repos with write on Contents, PRs, Issues, Actions, Workflows, Secrets, Pages, Deployments — expires **Dec 2027** (~12 months out). Actions+Secrets write on a public repo means a leaked token can poison CI and the installer build pipeline, not just push code.
- Fix: cut expiry to ~90 days with a rotation reminder; drop scopes the fleet doesn't use (Pages? Secrets?); consider one token per repo, or a GitHub App with per-installation tokens.
- Effort: M · Impact: Medium–High

**B-7. Installers are unsigned, unchecksummed, and the release notes teach bypass.**
- Evidence (verified): `build-installers.yml` publishes via `gh release create`; release notes state "Unsigned builds — see README for Gatekeeper/SmartScreen bypass steps." `deployment/build-binary.sh` confirms "no code signing." No SHA256SUMS or signature is published with any release asset.
- Risk: for a soon-to-be-public AGPL project, training users to bypass OS warnings is exactly the habit a typosquatted/mirrored malicious build exploits; there is no out-of-band integrity check for a downloaded binary.
- Fix: publish a `SHA256SUMS` file with every release now (S); add Authenticode signing (Windows) and Apple notarization (macOS) when budget allows (M).
- Effort: S (checksums) / M (signing) · Impact: Medium

**B-8. No dependency-vulnerability scanning; incomplete pinning; no Dependabot config.**
- Evidence (verified): neither workflow runs pip-audit, `npm audit`, CodeQL, or any SCA tool. There is **no `.github/dependabot.yml`**, so no scheduled version-update PRs. `backend/requirements.txt`: 44 entries, only 27 pinned with `==`, zero `--hash` pinning. Frontend has a lockfile (good). A `dependabot/...vite-7.3.8` branch exists, suggesting security updates may be enabled in GitHub settings — **could not verify**.
- Risk: a known-CVE dependency (this stack processes untrusted feed content and wallet-adjacent data) sits unpatched and unannounced indefinitely.
- Fix: add dependabot.yml (pip, npm, github-actions; weekly), add pip-audit + `npm audit --audit-level=high` jobs to CI, pin the remaining requirements.
- Effort: S · Impact: Medium

**B-9. Refresh-token rotation without observed reuse detection.**
- Evidence (verified in `auth_core_router.py` `/refresh`): a new refresh token is issued and revocation/session/bulk checks run — but the *presented* token's JTI is not revoked in the endpoint, and there is no reuse-of-old-token detection. (Could not verify whether revocation happens in a helper not visible in the endpoint body.)
- Risk: a stolen refresh token works in parallel with the legitimate one for up to 7 days, silently.
- Fix: revoke the presented JTI at rotation; if a revoked refresh JTI is ever presented again, kill the whole session family and alert.
- Effort: M · Impact: Medium

### LOW

**B-10. Access JWT travels in the WebSocket URL query string.**
- Evidence (verified): frontend opens `/ws?token=<access JWT>` (`NotificationProvider.tsx`, `gameSocket.ts`). Backend validates type/revocation and enforces an Origin allowlist (good). URLs land in browser history and any access log that records request lines; some locations in the fedora nginx conf set `access_log off`, but **could not verify** the `/ws` location specifically. Mitigant: access tokens live only 30 minutes.
- Fix: exchange the JWT for a short-lived single-use WS ticket over HTTPS, or pass the token via `Sec-WebSocket-Protocol`. Confirm `/ws` access logging is off meanwhile.
- Effort: M · Impact: Low

**B-11. One HS256 secret signs every token type; no rotation story.**
- Evidence (verified): access, refresh, MFA, device-trust, and the speculative-calibration tokens all sign with the same `jwt_secret_key`/HS256 (type claims are checked — good). Rotating the secret logs out everyone and invalidates everything at once, so in practice it never rotates.
- Fix: document a rotation runbook; give the calibration/apply tokens their own signing key so the blast radii separate.
- Effort: S/M · Impact: Low

**B-12. SSRF residual on article fetching (accept-and-monitor).**
- Evidence (verified): the article pipeline is a model implementation — domain allowlist from the sources table, `validate_url_not_internal` *resolves DNS* and blocks private/loopback/metadata IPs, redirects are followed manually with every hop re-validated, 5-hop cap. Residuals: redirect targets are deliberately not allowlist-bound (only not-internal), and there is a theoretical DNS TOCTOU window between validation and connect.
- Fix (optional): pin the validated IP at connect time. Otherwise accept.
- Effort: M · Impact: Low

---

## Verified good (no action needed)

- Passwords: bcrypt, plus a dummy-hash timing-equalization path on login.
- TOTP secrets stored **Fernet-encrypted**; exchange/AI credentials Fernet-encrypted with MultiFernet (rotation-capable); missing `ENCRYPTION_KEY` raises at startup rather than falling back.
- Default JWT secret is rejected twice (config validator in production mode + unconditional startup refusal in `main.py`); prod secret verified non-default, 43 chars.
- Auth endpoints are rate-limited individually: login (IP+username), signup, MFA, email resend, refresh (60/h/user), change-password (5/15 min). Bulk revocation via `tokens_valid_after` + per-JTI revocation + server-side sessions all exist.
- CORS: explicit origin list; a validator rejects `*` combined with `allow_credentials=True`; prod origins contain no wildcard.
- Live headers on bigtruckincrypto.com (checked 2026-12-17): CSP with `script-src 'self'` (+TradingView), `frame-ancestors 'none'`, HSTS `max-age=31536000`, plus nosniff / X-Frame-Options DENY on the API. (Nit: HSTS lacks `includeSubDomains`/`preload`.)
- CI hygiene: `ci.yml` runs with `permissions: contents: read`; **every** action in both workflows is pinned by full commit SHA; gitleaks scans full history on push/PR; the local pre-commit hook fails closed when gitleaks is missing.
- `.gitignore` covers `.env` and `.env.*` (template excepted); host env/state files are mode 600 (`~/ZenithGrid/backend/.env`, `~/.zenithgrid/*.json`).
- News ingestion XSS surface is minimal: no raw-HTML rendering path in the frontend; feed HTML is reduced to text/markdown server-side.
- No Coinbase withdrawal-initiation code paths exist (see B-1 for the credential-scope caveat).
- Deploy-mistake risk is shrinking: the zgctl stale-tag guard (refuses non-newest tags without `--allow-stale`) was landing via PR the same day as this review.

## Could not verify

- Coinbase-side permission scope / IP allowlist for any live key (portal-only) — B-1.
- GitHub secret scanning & push protection status, and main branch-protection rules (agent token lacks Administration; API returned null/403) — B-3.
- Whether Dependabot *security* updates are enabled in repo settings — B-8.
- Whether the presented refresh token's JTI is revoked outside the `/refresh` endpoint body — B-9.
- Whether the live nginx `/ws` location disables access logging — B-10.
- Rust backend-rs auth/session handling in depth (shares the JWT model by design; parity-tested, but not line-reviewed for this lens).
