# Lens C — The Tool-Wielder Surface: code mitigations for agent-era threats
Author: Lapis (parent), written independently before reading Lens A2/B results.
Scope per Louis (Dec 17, 2026): strictly software/code mitigations; Cloudflare config allowed; no host/network/hardware.

## Threat model in one paragraph
The realistic attacker of a system like this in 2026 is not picking locks; they are
(a) feeding crafted content to an AI or an automated pipeline that has authority,
(b) stealing or abusing a long-lived token with broad scope, or
(c) riding a trusted channel (a dependency, an installer, a deploy path) into the box.
ZenithGrid has all three surfaces: it ingests ~153 untrusted news feeds, it is operated
partly by AI agents holding a broad GitHub PAT, and it deploys code that trades real money.

## Items (priority order)

1. **Startup self-check on exchange-key scope (code, S, HIGH).**
   The trader should verify at startup that its Coinbase API key CANNOT withdraw,
   and refuse to trade (halt + alert) if withdrawal permission is present. A stolen
   trade-only key can make bad trades; a stolen withdrawal-capable key can drain the
   account. This converts a configuration hope into a code-enforced invariant.
   Same pattern for any future exchange/broker key.

2. **Hard trading kill-switch + spend velocity limits in code (code, M, HIGH).**
   A persisted halt flag the trader checks before every order (settable from the UI
   and by an env var), plus code-level circuit breakers: max order size, max daily
   notional, max orders/minute, and a dead-man's switch if the market stream or the
   health endpoint goes stale (we already detect staleness for warmup; reuse it).
   Today's shadow-eval stall showed automation can degrade silently for hours;
   the same silence in the order path is the expensive version.

3. **Treat all ingested news content as hostile input (code, S-M, HIGH).**
   153 RSS/YouTube sources are attacker-controllable text rendered in Louis's reader.
   Mitigations: strict HTML sanitization on ingest (allowlist, no scripts/event
   handlers), render article bodies as text/sanitized DOM only, CSP that forbids
   inline script, and never let feed content reach any AI prompt or tool call
   unsanitized/unfenced. If any AI feature ever summarizes or acts on news, the
   content must be fenced as data, never instructions (prompt-injection boundary).

4. **Shrink and split the agent GitHub token (config/code-adjacent, S, HIGH).**
   The muse-cloud-agent PAT covers 4 repos with Contents/PR/Actions/Secrets write
   for a year. A leaked or manipulated agent session could push code that trades.
   Mitigations: per-repo tokens where feasible, drop Secrets/Pages scope if unused,
   shorter expiry with a renewal reminder, and require CI + status checks on main
   (already partly there) so a token alone cannot land unreviewed code on main.
   Add a repo-level rule: no direct pushes to main, PR-only (agents included).

5. **Deploy-path integrity in code (code, S, MED).**
   zgctl already refuses migration releases and (once the stale-guard PR lands)
   stale tags. Extend the same pattern: verify the tag's commit is reachable from
   origin/main and signed/annotated as expected before deploying; log every deploy
   (who/what/when) to an append-only record the trader itself cannot rewrite.

6. **Audit log for money-moving and admin actions (code, M, MED).**
   Append-only application log (DB table with insert-only grants, or hash-chained
   file) for: logins, TOTP events, API-key changes, bot create/start/stop, sync
   operations, manual trades, deploy events. Today's forensics on the shadow stall
   were possible because journals existed; the order/admin path deserves the same.

7. **Session and token hygiene in the app (code, S-M, MED).**
   Short-lived access JWTs with refresh rotation and reuse detection; revoke-all
   sessions on password/TOTP change; TOTP required for sensitive actions (API key
   changes, enabling live trading) as a step-up check, not just at login.

8. **Secrets never in code, proven continuously (code/CI, S, MED).**
   gitleaks baseline exists (PR #71). Add push-protection-style CI gating on every
   PR (not just full-mode dispatch), plus a pre-merge check that .env-shaped files
   are never tracked. Rotate the Secure Vault site password for bigtruckincrypto
   on a schedule; the cloud-browser session's 30-day device trust should be an
   explicit, expiring exception, not a silent default.

9. **Dependency and CI hardening in code (code/CI, S-M, MED).**
   Pin GitHub Actions by SHA, set workflow token permissions to least-privilege
   per job, require the secret-scan + test gates as branch-protection checks,
   and let dependabot bumps (like the open vite one) flow through the same gates
   instead of piling up unmerged.

10. **Agent operating rules as code, not just convention (code, M, MED).**
    The standing rules (no real trading by agents, no direct pushes to main,
    deploy-failure = report never retry) currently live in prose. Encode the
    enforceable ones: branch protection (system-enforced), zgctl guards
    (code-enforced), trader paper/live separation enforced by account-type checks
    in code so an agent-driven session physically cannot place a live order
    without Louis's own step-up.

## What I deliberately left out
Host OS, firewall, SSH, Tailscale ACLs, hardware — excluded by Louis's scope.
Cloudflare edge items are Lens A2's brief; application/auth/supply-chain depth
is Lens B's. Overlaps will be reconciled in the synthesis.
