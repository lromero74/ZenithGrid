# Quant Research Simulator — Summary (M0–M4)

Research tooling only (`scripts/research/quant/`, tests in
`backend/tests/research/test_quant_sim.py`). No trader impact; nothing here
trades, and no QR- bots were created.

## Archive coverage (2026-11-30, `~/zenith-research/candles/`)

- ONE_DAY: 155 coins (65 at M2 time; 15-minute backfill still running).
- ONE_HOUR: 157 coins, median ~8419 bars (~350d); span ~376d.
- FIFTEEN_MINUTE: 156 files, still filling — not used yet.

## Method

Daily DCA/safety-order simulator in the `quick_dca.py` family (M0 repro
matches it bit-for-bit on synthetic and real data): adverse-first intrabar
order (SO fills on the low, then stop, then TP on the high), entry signal
on the prior close filled at the open, fee 0.5%/side + 10bps slippage.

Search (M2/M3): random sampling then tournament/mutation/crossover evolution
with elitism over (rsi_in, tp, n_so, so_step, so_scale, so_vol, trail, MTF
gate), scored by aggregate gain across ALL coins. Walk-forward on UTC
calendar folds with per-coin eligibility (30-bar warm-up, bars through
t_hi, 200-bar minimum). Selection uses TRAIN fitness only; the champion is
scored ONCE on the unseen test range. Baselines on the same folds: equal-
weight buy-hold, best-of-N random by the train rule, fold BTC (regime),
and a driftless random-walk null panel. Robustness = min over folds;
families = genome-distance clusters rescored on every fold.

## Folds and results

Daily (M2): 6 x 180d test folds, 720d expanding train, 65 coins (43-63/fold).

| arm | test mean | train mean | buy-hold | random-rule | null |
|---|---|---|---|---|---|
| daily seed 0 | +0.238 | +1.248 | -0.067 | +0.087 | -0.008 |
| daily seed 1 | +0.234 | +1.458 | -0.067 | +0.114 | +0.003 |
| daily MTF-hourly | +0.227 | +1.061 | -0.067 | +0.108 | -0.015 |

Hourly (M3): 6 x 45d test folds (60d tests do not fit the 376d span),
60d expanding train, 157 coins (90-127/fold), 5 seeds.

| seeds | test mean | spread | buy-hold | random-rule | null |
|---|---|---|---|---|---|
| 0-4 | -0.015 | (-0.118, +0.025) | -0.056 | -0.017 | +0.045* |

\* unscaled sigma; -0.002 at realistic hourly sigma (see null control).

Regime (hourly, by fold BTC): up (n=10) +0.009, down (n=15) -0.034,
flat (n=5) -0.002. Trades/coin mean 3.1 (early folds as low as 0.1 —
13 trades over 113 coins). Families (30 champions): best n=16
robust_min -0.048 (all seeds+folds); closest-to-flat n=4 robust_min
-0.005. Champions are real DCA shapes (n_so 3-5, TP 4-15%, trail 0-6%).

Daily vs hourly: the daily arm (+0.24 test mean, 2 seeds, 65 coins, all 6
folds in the 2025-26 bear/flat stretch, train gap +1.0) was never
robustness-scored (no min-over-folds, only 2 seeds) and the better-powered
hourly arm (5 seeds, 157 coins) is negative; treat the daily positive as
UNCONFIRMED, not evidence of an edge.

## Bugs found and fixed (all with regression tests)

1. **Selection on test windows** (NO-GO #15033): fitness maximized mean
   test return. Fix: train-only selection; scramble-test-bars test proves
   test data cannot steer selection.
2. **No calendar alignment** (NO-GO #15033): absolute bar indices mixed
   listing regimes. Fix: UTC-range folds + same-dates-despite-listing test.
3. **Window slicing bug** (NO-GO #15037): prices not sliced with the window
   (sim read first bars against window RSI; headline +8.0 void). Fix: slice
   prices; window-vs-standalone equality tests (incl. MTF, buy-hold).
4. **Trailing-stop leak** (NO-GO #16652): same-bar high ratcheted the peak
   before the low was tested (+2.66 on driftless walks; headline +4.6 void).
   Fix: adverse-first stop on the PRIOR peak, ratchet after, gap-down fills
   at open; null property test (30 genomes, mean<=0.05/max<=0.25 — fails on
   old code at mean +0.127).
5. **Null log-drift** (M4): zero-mean log walks drift UP by exp(+s^2*T/2).
   Fix: log-mean -s^2/2 so E[price] is flat; sigma scaled by sqrt(bar size);
   driftless-price unit test (fails on old formula).

## Conclusion

**No robust edge in this archive at daily or hourly scale.** Evolved
configs beat buy-hold but only match the random-rule on unseen hourly
folds; every family's robustness-min is below zero; the train/test gap
persists. What would change it: robust_min > 0 across 6+ folds x 5+ seeds
with null ~= 0 at realistic sigma, then live-paper forward validation
(live spreads and partial fills are harsher than the modeled 10bps).

## QR- status

Alt-bot configs for Louis's acct-3 bots 146-149 were proposed as a room
table ONLY (T-quant-sim-m3 #16727), marked NOT RECOMMENDED against the
numbers above. No QR- bots created; creation stays stopped pending
orchestrator sign-off. Mapping notes live in the M3 REVIEW-REQ: sim trail
semantics and the MTF gate are inexpressible in live strategy keys.
