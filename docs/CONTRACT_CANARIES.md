# Third-party contract canaries

Louis, 2026-10-12: *"unit-tests should confirm availability of 3rd party
services and flag when it seems the contract has changed."*

This is the suite that does it. It is not part of the offline unit suite: the
offline suite stays network-free, and these tests are skipped unless
`CONTRACT_LIVE=1` is set.

## The two verdicts (why they are not just "failed")

| Verdict | Meaning | Reaction |
| --- | --- | --- |
| `CONTRACT-CHANGED` | The upstream answered normally, but not in the shape our parsers depend on | Treat as a real bug in OUR integration. Precedent: Microsoft moved the edge-tts endpoint and every read-aloud quietly fell back to the local voice for weeks |
| `UNAVAILABLE` | The upstream did not answer: DNS/TLS/timeout/429/5xx | Usually transient. Retry; only chase if it persists |
| `UNCLASSIFIED` | A failure the runner cannot label | Treat as a real failure until triaged (never a silent pass) |

"Upstream is down" and "upstream changed under us" need different reactions, so
they must never collapse into one "tests failed" line.

## What is covered

Registered in `CANARY_REGISTRY` (`backend/tests/contract/test_third_party_contract.py`);
`tests/contract/test_contract_suite_integrity.py` fails if a registry entry and
a live test stop matching, so the suite cannot silently shrink.

| Surface | Why it matters |
| --- | --- |
| Coinbase Advanced Trade public (products, price, candles, order book) | Prices/candles/book feed every valuation, indicator and depth-aware sizing |
| News RSS feeds (a few of the app's own seeded feeds) | Feed format changes silently empty the news surface |
| CoinGecko markets | Supply ratios for delist risk |
| AWS SES send quota | Mail delivery (skips when the environment has no credentials) |
| Alternative.me Fear & Greed | Index value/classification drive the fear/greed indicator and news metrics |
| blockchain.info block height | Plain-integer height for the news metrics surface |
| mempool.space (mempool, fees, hashrate) | Congestion/fee/hashrate keys for the news metrics surface |
| US Treasury debt + FRED GDP | Debt fields and GDP observations for the debt-to-GDP ratio (FRED skips loudly while the hardcoded DEMO_KEY is rejected — the app falls back to 28T GDP, so this is a known-degraded surface until a real FRED key is provisioned) |
| CoinCap icons | Icon proxy silently falls back to SVG when CoinCap stops serving |
| AI providers (auth-only list-models, per configured key) | Key resolution via the app's own get_ai_client plus the model surface AI features need (skips providers with no key) |

Where possible the canaries drive **the application's own parsers**
(`list_products`, `get_candles_strict`, `fetch_supply_table`, `feedparser` over
the seeded feed list) against the live upstream. If upstream changes shape, our
parser is what breaks — a canary that runs it is a real contract test, while a
hand-rolled duplicate of the parsing would drift and prove nothing.

The edge-tts endpoint is deliberately **not** duplicated here: it already has
live canaries in `tests/services/test_edge_tts_endpoint.py`
(`TTS_LIVE_CANARY=1`, PyPI release watch).

## Running it

Pre-deploy (a NO-GO gate — nonzero means do not deploy):

```bash
CONTRACT_LIVE=1 python3 scripts/contract_canaries.py --host "$(hostname)"
```

That runs the marked suite, prints the verdict, and exits `0` green, `1` on any
failure, `2` when it *refuses* to run because `CONTRACT_LIVE` is unset. The
refusal is the point: "we did not check" must never look like "we checked and
it was fine". Useful flags: `--json PATH` (machine-readable report),
`--dry-run`, `--quiet`, `--host NAME`.

Hourly on fedora, with email:

```bash
BACKEND_ENV=/home/louis/ZenithGrid/backend/.env ALERT_TO=you@example.com \
  bash scripts/contract-canary-alert.sh
```

The wrapper (`scripts/contract-canary-alert.sh`) runs the canaries, emails the
verdict once per incident through the app's own SES config, suppresses repeats
with a marker file, clears the marker on recovery, and exits with the runner's
code so `systemctl status` shows a failed unit while the canaries are red. Mail
settings are grep-ed out of `backend/.env` — never sourced (it holds a
multi-line PEM).

## Installing the hourly timer on fedora

```bash
install -m 0644 deployment/fedora/zenithgrid-contract-canaries.service \
  ~/.config/systemd/user/
install -m 0644 deployment/fedora/zenithgrid-contract-canaries.timer \
  ~/.config/systemd/user/
mkdir -p ~/.config/zenithgrid-contract-canaries
printf 'ALERT_TO=you@example.com\n' > ~/.config/zenithgrid-contract-canaries/env
chmod 600 ~/.config/zenithgrid-contract-canaries/env
systemctl --user daemon-reload
systemctl --user enable --now zenithgrid-contract-canaries.timer
systemctl --user list-timers zenithgrid-contract-canaries.timer
```

The recipient lives in a host-only `EnvironmentFile` (mode 600) so no address
is committed. The unit is intentionally **not** `PartOf`/`WantedBy`
`zenithgrid.target`: it is a check, not a service, so a stack restart, a stack
stop or a deploy must not restart it or mark it healthy. Its environment comes
from `deployment/fedora/run-contract-canaries.sh`, which sources
`backend/.env.banmonitor` like `run-web.sh` does.

## Adding a canary

1. Add the live test to `backend/tests/contract/test_third_party_contract.py`,
   raising `ThirdPartyUnavailable` for "did not answer" and
   `ThirdPartyContractChanged` for "answered, wrong shape". Anything else is
   reported as `UNCLASSIFIED` — acceptable, but say why in the test.
2. Register it in `CANARY_REGISTRY` with the `service` and what breaks if it
   fails.
3. If it needs a new exception type, add it to `EXCEPTION_VERDICTS` in
   `scripts/contract_canaries.py`; the runner tests fail otherwise.

## Honest limitations

- **The SES canary skips without credentials** (`AWS_*` or `BACKEND_ENV`). On
  fedora, `run-contract-canaries.sh` supplies them, so the hourly prod run does
  cover mail; a dev machine reports `skipped`, which is why the runner prints
  skipped cases explicitly rather than only counting passes.
- **The alert email itself is exercised only by the prod unit.** In a
  dev environment the wrapper prints `ALERT-SKIPPED` instead of sending, so
  the send path is unverified until the timer runs on fedora. The code path is
  the same one `scripts/steal-alert.sh` uses in production.
- **Cost**: a handful of public GETs per run (~20–80 s). Run hourly on one
  host; that stays far under Coinbase's public rate limits. Do not add
  authenticated or high-volume probes here.
- These canaries prove *shape*, not *values*: a price of 0 for BTC-USD is
  caught, a plausible-but-wrong price is not.
