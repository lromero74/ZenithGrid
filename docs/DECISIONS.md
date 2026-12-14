# Decision log

Newest first. Louis (CEO) sets direction and delegates prioritization; Claude (orchestrator) decides,
drives the work, keeps Louis informed with short updates, and records each decision here with the reason.
Only things that need a physical action or a spend decision go to Louis.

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
