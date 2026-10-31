//! Differential gate for the single-candle checkpoint path (P1c R1).
//!
//! Seeded randomized sequences run the legacy full-send against one namespace
//! and the incremental path (with automatic full-send heal) against a twin
//! namespace on a REAL valkey, and require byte-identical state after every
//! step: clean appends below/at capacity, resends, tail amendments, gaps,
//! older-than-tail, stale checkpoints, duplicates, out-of-order and malformed
//! stored entries, middle mutations, capacity edges, evictions, missing or
//! garbage checkpoints, and caller-shape diverts. Needs `redis-server` on
//! PATH; skips with an explicit reason when it is missing so bare-env stays
//! green.

mod common;

use std::collections::HashMap;
use std::time::Duration;

use zenith::stream::checkpoint::{
    CandleCheckpointStore, CheckpointFlushSummary, DivertReasons, FlushMode, Namespace,
    TOKEN_SUFFIX_LEN, decode_candle, encode_candle,
};
use zenith::stream::models::ClosedCandle;

const PRODUCT: &str = "BTC-USD";
const TIMEFRAME: &str = "ONE_MINUTE";
const INTERVAL: i64 = 60;
const BASE: i64 = 1790006400; // timeframe-aligned
const TTL: i64 = 3600;
const SEQUENCES: usize = 3000;
const RNG_SEED: u64 = 0x51C0E47;
const SAVE_TIMEOUT: Duration = Duration::from_secs(10);

/// Deterministic xorshift64: no extra deps, reproducible sequences.
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        let mut x = self.0;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        self.0 = x;
        x
    }

    fn below(&mut self, n: u64) -> u64 {
        assert!(n > 0);
        self.next() % n
    }
}

fn candle(start: i64) -> ClosedCandle {
    candle_with(start, "100.5")
}

fn candle_with(start: i64, close: &str) -> ClosedCandle {
    let raw = format!(
        "{{\"v\":2,\"s\":{start},\"o\":\"100.1\",\"h\":\"101.2\",\"l\":\"99.9\",\
         \"c\":\"{close}\",\"q\":\"3\",\"n\":4,\"x\":false,\"xn\":0,\"xt\":0}}"
    );
    decode_candle(PRODUCT, TIMEFRAME, &raw).unwrap()
}

fn window(first: i64, n: usize) -> Vec<ClosedCandle> {
    (0..n)
        .map(|i| candle(first + i as i64 * INTERVAL))
        .collect()
}

fn raws(candles: &[ClosedCandle]) -> Vec<String> {
    candles.iter().map(|c| encode_candle(c).unwrap()).collect()
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Expect {
    Incremental,
    Fallback,
}

type Store = CandleCheckpointStore<redis::aio::MultiplexedConnection>;

struct Twin {
    reference: Store,
    candidate: Store,
    raw: redis::aio::MultiplexedConnection,
    series: (String, String),
    ref_keys: (String, String),
    new_keys: (String, String),
}

impl Twin {
    async fn new(raw: redis::aio::MultiplexedConnection) -> Self {
        let reference = CandleCheckpointStore::new(raw.clone(), TTL, Namespace::python()).unwrap();
        let candidate = CandleCheckpointStore::new(raw.clone(), TTL, Namespace::shadow()).unwrap();
        let series = (PRODUCT.to_string(), TIMEFRAME.to_string());
        let ref_keys = (
            reference.checkpoint_key(PRODUCT, TIMEFRAME).unwrap(),
            reference.history_key(PRODUCT, TIMEFRAME).unwrap(),
        );
        let new_keys = (
            candidate.checkpoint_key(PRODUCT, TIMEFRAME).unwrap(),
            candidate.history_key(PRODUCT, TIMEFRAME).unwrap(),
        );
        Self {
            reference,
            candidate,
            raw,
            series,
            ref_keys,
            new_keys,
        }
    }

    /// Install an identical stored state on both namespaces: history entries,
    /// an optional checkpoint, and fresh TTLs. Side keys are wiped too: a
    /// stale `:h` from the previous step would attest removed content, and
    /// every step must start from the restore state (then prime below).
    async fn reset(&mut self, stored: &[String], checkpoint: Option<&str>) {
        let mut pipe = redis::pipe();
        pipe.cmd("DEL")
            .arg(&self.ref_keys.0)
            .arg(&self.ref_keys.1)
            .arg(format!("{}:h", self.ref_keys.1))
            .arg(&self.new_keys.0)
            .arg(&self.new_keys.1)
            .arg(format!("{}:h", self.new_keys.1));
        if !stored.is_empty() {
            pipe.cmd("RPUSH").arg(&self.ref_keys.1).arg(stored);
            pipe.cmd("RPUSH").arg(&self.new_keys.1).arg(stored);
        }
        if let Some(ck) = checkpoint {
            pipe.cmd("SET").arg(&self.ref_keys.0).arg(ck);
            pipe.cmd("SET").arg(&self.new_keys.0).arg(ck);
        }
        pipe.cmd("EXPIRE").arg(&self.ref_keys.1).arg(TTL);
        pipe.cmd("EXPIRE").arg(&self.new_keys.1).arg(TTL);
        if checkpoint.is_some() {
            pipe.cmd("EXPIRE").arg(&self.ref_keys.0).arg(TTL);
            pipe.cmd("EXPIRE").arg(&self.new_keys.0).arg(TTL);
        }
        pipe.query_async::<()>(&mut self.raw).await.unwrap();
    }

    async fn read_side(
        raw: &mut redis::aio::MultiplexedConnection,
        ck: &str,
        hk: &str,
    ) -> (Vec<String>, Option<String>, i64) {
        redis::pipe()
            .cmd("LRANGE")
            .arg(hk)
            .arg(0)
            .arg(-1)
            .cmd("GET")
            .arg(ck)
            .cmd("TTL")
            .arg(hk)
            .query_async(raw)
            .await
            .unwrap()
    }

    /// One differential step: reference full-send vs candidate incremental
    /// from an identical stored state; requires identical end state, the
    /// expected decision, and the expected EVAL count (1 clean incremental,
    /// 2 declined-then-healed, 1 diverted-direct). The caller contract is
    /// latest-excluded: `history` is the pre-image window (the incoming
    /// `latest` is NOT its tail), mirroring the flush path after the
    /// restore-prime-flush sequence. `reset` wipes side keys, then the
    /// candidate primes from the freshly installed stored state exactly
    /// like production does after a restore — so every step tests the
    /// steady-state protocol, while the decline path has its own test.
    async fn run_step(
        &mut self,
        seq: usize,
        cls: &str,
        step: (
            Vec<String>,
            Option<String>,
            Vec<ClosedCandle>,
            ClosedCandle,
            Expect,
            usize,
            bool,
        ),
        capacity: usize,
    ) -> (usize, usize) {
        let (stored, checkpoint, history, latest, expect, expect_evals, with_histories) = step;
        self.reset(&stored, checkpoint.as_deref()).await;
        self.reference
            .set_history_capacities(&[(self.series.clone(), capacity)])
            .unwrap();
        self.candidate
            .set_history_capacities(&[(self.series.clone(), capacity)])
            .unwrap();
        let primed = self
            .candidate
            .prime_side_keys(std::slice::from_ref(&self.series))
            .await;
        assert_eq!(
            primed,
            usize::from(!stored.is_empty()),
            "seq {seq} {cls}: restore prime (stored={}, primed={primed})",
            stored.len(),
        );
        let histories = if with_histories {
            HashMap::from([(self.series.clone(), history)])
        } else {
            HashMap::new()
        };
        self.reference
            .save_checkpoints(
                std::slice::from_ref(&latest),
                &histories,
                Some(SAVE_TIMEOUT),
                FlushMode::Full,
            )
            .await
            .unwrap_or_else(|e| panic!("seq {seq} {cls}: reference full-send failed: {e}"));
        let summary = self
            .candidate
            .save_checkpoints_isolated(
                std::slice::from_ref(&latest),
                &histories,
                Some(SAVE_TIMEOUT),
                FlushMode::Incremental,
            )
            .await;
        assert!(
            summary.failed.is_empty(),
            "seq {seq} {cls}: candidate failed: {:?}",
            summary.failed
        );
        assert_eq!(
            summary.written,
            vec![self.series.clone()],
            "seq {seq} {cls}: written"
        );
        match expect {
            Expect::Incremental => assert!(
                summary.incremental == 1 && summary.fallback == 0,
                "seq {seq} {cls}: expected incremental, got {summary:?}"
            ),
            Expect::Fallback => assert!(
                summary.fallback == 1 && summary.incremental == 0,
                "seq {seq} {cls}: expected fallback, got {summary:?}"
            ),
        }
        assert_eq!(
            summary.evals,
            expect_evals,
            "seq {seq} {cls}: EVAL count {summary:?} {:?}",
            self.candidate.divert_reasons()
        );
        let (ref_hist, ref_ck, ref_ttl) =
            Self::read_side(&mut self.raw, &self.ref_keys.0, &self.ref_keys.1).await;
        let (new_hist, new_ck, new_ttl) =
            Self::read_side(&mut self.raw, &self.new_keys.0, &self.new_keys.1).await;
        assert_eq!(ref_hist, new_hist, "seq {seq} {cls}: history diverged");
        assert_eq!(ref_ck, new_ck, "seq {seq} {cls}: checkpoint diverged");
        assert!(
            ref_ttl > 0 && new_ttl > 0,
            "seq {seq} {cls}: TTL missing ({ref_ttl}/{new_ttl})"
        );
        (summary.incremental, summary.fallback)
    }
}

fn try_start_redis() -> Option<common::Server> {
    match std::process::Command::new("redis-server")
        .arg("--version")
        .output()
    {
        Ok(output) if output.status.success() => Some(common::start_redis()),
        _ => {
            eprintln!(
                "SKIP checkpoint_incremental: no redis-server on PATH; \
                 the differential test needs a real valkey"
            );
            None
        }
    }
}

/// Plain resend body shared by classes whose draw is too narrow.
fn resend_body(
    history: Vec<ClosedCandle>,
) -> (
    Vec<String>,
    Option<String>,
    Vec<ClosedCandle>,
    ClosedCandle,
    Expect,
    usize,
    bool,
) {
    let stored = raws(&history);
    let ck = stored.last().cloned();
    let latest = history.last().unwrap().clone();
    (stored, ck, history, latest, Expect::Incremental, 1, true)
}

#[tokio::test]
async fn incremental_matches_full_send_on_seeded_sequences() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut twin = Twin::new(raw).await;
    let mut rng = Rng(RNG_SEED);
    let (mut sequences, mut incremental, mut fallback) = (0usize, 0usize, 0usize);
    let mut class_hits = [0usize; 20];

    for seq in 0..SEQUENCES {
        let class = rng.below(20) as usize;
        // Small capacities force trims and wraps; occasionally go wide.
        let capacity = if rng.below(10) < 7 {
            1 + rng.below(6) as usize
        } else {
            7 + rng.below(34) as usize
        };
        let first = BASE + rng.below(500) as i64 * INTERVAL;
        let n = 1 + rng.below(capacity as u64) as usize;
        let history = window(first, n);
        let stored_raw = raws(&history);
        class_hits[class] += 1;

        // Each body is total over its draw (narrow draws degrade inside).
        let (stored, checkpoint, h, latest, expect, evals, with_histories): (
            Vec<String>,
            Option<String>,
            Vec<ClosedCandle>,
            ClosedCandle,
            Expect,
            usize,
            bool,
        ) = match class {
            // 0: clean append below capacity. The caller window is the
            // pre-image (latest excluded): for n == 1 it is empty, so the
            // caller diverts direct to full-send (1 EVAL); otherwise the
            // append goes incremental (1 EVAL).
            0 => {
                let stored = if n == 1 {
                    Vec::new()
                } else {
                    stored_raw[..n - 1].to_vec()
                };
                let ck = stored.last().cloned();
                let latest = history.last().unwrap().clone();
                let pre_image = history[..n - 1].to_vec();
                let (expect, evals) = if n == 1 {
                    (Expect::Fallback, 1)
                } else {
                    (Expect::Incremental, 1)
                };
                (stored, ck, pre_image, latest, expect, evals, true)
            }
            // 1: steady-state append at capacity (trimmed head). The caller
            // window is the pre-image including the evicted head (latest
            // excluded). At capacity 1 the append is degenerate (a 1-wide
            // cap-3 is unprovable) so the caller diverts direct (1 EVAL);
            // otherwise shape 3 goes incremental (1 EVAL).
            1 => {
                if n != capacity {
                    resend_body(history.clone())
                } else {
                    let mut stored = vec![encode_candle(&candle(first - INTERVAL)).unwrap()];
                    stored.extend_from_slice(&stored_raw[..n - 1]);
                    let ck = stored.last().cloned().unwrap();
                    let latest = history.last().unwrap().clone();
                    let mut pre_image = vec![candle(first - INTERVAL)];
                    pre_image.extend_from_slice(&history[..n - 1]);
                    let (expect, evals) = if capacity == 1 {
                        (Expect::Fallback, 1)
                    } else {
                        (Expect::Incremental, 1)
                    };
                    (stored, Some(ck), pre_image, latest, expect, evals, true)
                }
            }
            // 2: identical resend.
            2 => resend_body(history.clone()),
            // 3: tail amendment (same start, corrected close). The caller
            // window is the pre-image with the OLD tail (latest excluded);
            // shape 4 proves it and LSETs the replacement (1 EVAL).
            3 => {
                let mut amended = history.clone();
                let tail_start = amended.last().unwrap().start;
                *amended.last_mut().unwrap() = candle_with(tail_start, "101.1");
                let latest = amended.last().unwrap().clone();
                (
                    stored_raw.clone(),
                    stored_raw.last().cloned(),
                    history.clone(),
                    latest,
                    Expect::Incremental,
                    1,
                    true,
                )
            }
            // 4: stale checkpoint (a newer close won the race).
            4 => {
                let latest = history.last().unwrap().clone();
                (
                    stored_raw.clone(),
                    Some(encode_candle(&candle(first + 999 * INTERVAL)).unwrap()),
                    history.clone(),
                    latest,
                    Expect::Fallback,
                    2,
                    true,
                )
            }
            // 5: gap (incoming jumps over absent candles). Absent candles
            // are normal for sparse series and the Lua only needs the
            // payload to sort after the stored tail, so this is still one
            // incremental EVAL; the differential proves the state matches.
            5 => {
                let far = candle(first + (n as i64 + 2) * INTERVAL);
                // Keep the window within capacity.
                let base = if n < capacity {
                    history.clone()
                } else {
                    history[1..].to_vec()
                };
                // An empty pre-image has nothing to prove against.
                let expect = if base.is_empty() {
                    Expect::Fallback
                } else {
                    Expect::Incremental
                };
                (
                    stored_raw.clone(),
                    stored_raw.last().cloned(),
                    base,
                    far,
                    expect,
                    1,
                    true,
                )
            }
            // 6: older-than-tail (stored ran ahead of the caller).
            6 => {
                let mut stored = stored_raw.clone();
                stored.push(encode_candle(&candle(first + n as i64 * INTERVAL)).unwrap());
                let ck = stored.last().cloned().unwrap();
                let latest = history.last().unwrap().clone();
                (
                    stored,
                    Some(ck),
                    history.clone(),
                    latest,
                    Expect::Fallback,
                    2,
                    true,
                )
            }
            // 7: duplicate middle start in stored.
            7 => {
                let mut stored = stored_raw.clone();
                if n >= 2 {
                    stored.insert(1, stored_raw[1].clone());
                } else {
                    stored.push(stored_raw[0].clone());
                }
                let ck = stored.last().cloned();
                let latest = history.last().unwrap().clone();
                (
                    stored,
                    ck,
                    history.clone(),
                    latest,
                    Expect::Fallback,
                    2,
                    true,
                )
            }
            // 8: out-of-order stored entries.
            8 => {
                if n < 2 {
                    resend_body(history.clone())
                } else {
                    let mut stored = stored_raw.clone();
                    stored.swap(0, 1);
                    let ck = stored.last().cloned();
                    let latest = history.last().unwrap().clone();
                    (
                        stored,
                        ck,
                        history.clone(),
                        latest,
                        Expect::Fallback,
                        2,
                        true,
                    )
                }
            }
            // 9: malformed stored entry.
            9 => {
                let mut stored = stored_raw.clone();
                // Within the token suffix / probes (older middle entries are
                // probe-invisible by design; the forced heal converges them).
                let idx = n - 1 - rng.below(n.min(10) as u64) as usize;
                stored[idx] = "not-json{{{".to_string();
                let ck = stored_raw.last().cloned();
                let latest = history.last().unwrap().clone();
                (
                    stored,
                    ck,
                    history.clone(),
                    latest,
                    Expect::Fallback,
                    2,
                    true,
                )
            }
            // 10: middle mutation (repair-shaped correction the caller holds).
            10 => {
                if n < 3 {
                    resend_body(history.clone())
                } else {
                    let mut mutated = history.clone();
                    // Inside the token suffix (last K=16 window-minus-head
                    // entries): older divergence is probe-invisible by
                    // design and converges via the forced heal.
                    let mid = (n / 2).max(n.saturating_sub(10));
                    mutated[mid] = candle_with(mutated[mid].start, "100.9");
                    let latest = mutated.last().unwrap().clone();
                    (
                        stored_raw.clone(),
                        stored_raw.last().cloned(),
                        mutated,
                        latest,
                        Expect::Fallback,
                        2,
                        true,
                    )
                }
            }
            // 11: over-capacity stored window.
            11 => {
                let full = window(first, capacity);
                let full_raw = raws(&full);
                let mut stored = vec![encode_candle(&candle(first - INTERVAL)).unwrap()];
                stored.extend_from_slice(&full_raw);
                let ck = stored.last().cloned().unwrap();
                let latest = full.last().unwrap().clone();
                (stored, Some(ck), full, latest, Expect::Fallback, 2, true)
            }
            // 12: evicted history (stored shorter than the window).
            12 => {
                if n < 4 {
                    resend_body(history.clone())
                } else {
                    let latest = history.last().unwrap().clone();
                    (
                        stored_raw[n - 2..].to_vec(),
                        stored_raw.last().cloned(),
                        history.clone(),
                        latest,
                        Expect::Fallback,
                        2,
                        true,
                    )
                }
            }
            // 13: checkpoint key missing (history intact).
            13 => {
                let latest = history.last().unwrap().clone();
                (
                    stored_raw.clone(),
                    None,
                    history.clone(),
                    latest,
                    Expect::Incremental,
                    1,
                    true,
                )
            }
            // 14: checkpoint key garbage (undecodable prior).
            14 => {
                let latest = history.last().unwrap().clone();
                (
                    stored_raw.clone(),
                    Some("garbage{{{".to_string()),
                    history.clone(),
                    latest,
                    Expect::Incremental,
                    1,
                    true,
                )
            }
            // 15: empty stored with a multi-candle window (needs a seed).
            // Nothing is primed (prime skips empty lists), so the attempt
            // declines on the missing side key and heals (2 EVALs).
            15 => {
                if n < 2 {
                    // Cold single-candle seed declines (empty windows prove
                    // nothing) and heals with one full-send.
                    let latest = history.last().unwrap().clone();
                    (
                        Vec::new(),
                        None,
                        history.clone(),
                        latest,
                        Expect::Fallback,
                        2,
                        true,
                    )
                } else {
                    let latest = history.last().unwrap().clone();
                    (
                        Vec::new(),
                        None,
                        history.clone(),
                        latest,
                        Expect::Fallback,
                        2,
                        true,
                    )
                }
            }
            // 16: unsorted caller window. Swapping the tail fails legacy
            // validation on both sides before any EVAL; swapping the middle
            // passes validation, runs one declined EVAL, and heals.
            16 => {
                if n < 2 {
                    resend_body(history.clone())
                } else if n < 3 || rng.below(2) == 0 {
                    let mut shuffled = history.clone();
                    let last_idx = shuffled.len() - 1;
                    shuffled.swap(last_idx, last_idx - 1);
                    let bad = shuffled.last().unwrap().clone();
                    twin.reset(&stored_raw, stored_raw.last().map(String::as_str))
                        .await;
                    twin.reference
                        .set_history_capacities(&[(twin.series.clone(), capacity)])
                        .unwrap();
                    twin.candidate
                        .set_history_capacities(&[(twin.series.clone(), capacity)])
                        .unwrap();
                    let histories = HashMap::from([(twin.series.clone(), shuffled)]);
                    let ref_err = twin
                        .reference
                        .save_checkpoints(
                            std::slice::from_ref(&bad),
                            &histories,
                            Some(SAVE_TIMEOUT),
                            FlushMode::Full,
                        )
                        .await
                        .unwrap_err();
                    assert!(
                        format!("{ref_err}").contains("does not match its latest candle"),
                        "seq {seq} unsorted-tail: unexpected ref error {ref_err}"
                    );
                    let summary = twin
                        .candidate
                        .save_checkpoints_isolated(
                            std::slice::from_ref(&bad),
                            &histories,
                            Some(SAVE_TIMEOUT),
                            FlushMode::Incremental,
                        )
                        .await;
                    assert_eq!(summary.written.len(), 0, "seq {seq} unsorted-tail");
                    assert_eq!(summary.failed.len(), 1, "seq {seq} unsorted-tail");
                    assert_eq!(summary.evals, 0, "seq {seq} unsorted-tail: no EVAL");
                    let (ref_hist, ref_ck, _) =
                        Twin::read_side(&mut twin.raw, &twin.ref_keys.0, &twin.ref_keys.1).await;
                    let (new_hist, new_ck, _) =
                        Twin::read_side(&mut twin.raw, &twin.new_keys.0, &twin.new_keys.1).await;
                    assert_eq!(stored_raw, ref_hist, "seq {seq} unsorted-tail: ref wrote");
                    assert_eq!(ref_hist, new_hist, "seq {seq} unsorted-tail: diverged");
                    assert_eq!(ref_ck, new_ck, "seq {seq} unsorted-tail: ck diverged");
                    sequences += 1;
                    continue;
                } else {
                    let mut shuffled = history.clone();
                    shuffled.swap(0, 1);
                    let latest = shuffled.last().unwrap().clone();
                    (
                        stored_raw.clone(),
                        stored_raw.last().cloned(),
                        shuffled,
                        latest,
                        Expect::Fallback,
                        2,
                        true,
                    )
                }
            }
            // 17: latest ahead of the window: a clean steady-state append.
            // The caller window is already the pre-image, so shape 1 (or
            // shape 3 at capacity) proves and goes incremental (1 EVAL).
            // Only the degenerate 1-wide at-capacity append diverts (1 EVAL).
            17 => {
                let ahead = candle(first + n as i64 * INTERVAL);
                let (expect, evals) = if n == 1 && capacity == 1 {
                    (Expect::Fallback, 1)
                } else {
                    (Expect::Incremental, 1)
                };
                (
                    stored_raw.clone(),
                    stored_raw.last().cloned(),
                    history.clone(),
                    ahead,
                    expect,
                    evals,
                    true,
                )
            }
            // 18: no caller history at all (payload-only merge divert).
            18 => (
                stored_raw.clone(),
                stored_raw.last().cloned(),
                Vec::new(),
                history.last().unwrap().clone(),
                Expect::Fallback,
                1,
                false,
            ),
            // 19: capacity-one churn (resend, cold seed, shifted append).
            // Resend proves (1 EVAL). The cold seed carries no window, so
            // the caller diverts direct (1 EVAL). The shifted append is the
            // degenerate 1-wide cap-3: unprovable by construction, so the
            // caller diverts direct (1 EVAL) with the pre-image window.
            _ => {
                let variant = rng.below(3);
                let center = first + rng.below(50) as i64 * INTERVAL;
                let one = vec![candle(center)];
                let one_raw = raws(&one);
                let (stored, ck, h, latest, expect, evals, with_histories) = match variant {
                    0 => (
                        one_raw.clone(),
                        one_raw.last().cloned(),
                        one.clone(),
                        one.last().unwrap().clone(),
                        Expect::Incremental,
                        1,
                        true,
                    ),
                    1 => (
                        Vec::new(),
                        None,
                        Vec::new(),
                        one.last().unwrap().clone(),
                        Expect::Fallback,
                        1,
                        false,
                    ),
                    _ => {
                        let prev = candle(center - INTERVAL);
                        (
                            vec![encode_candle(&prev).unwrap()],
                            Some(encode_candle(&prev).unwrap()),
                            vec![prev],
                            one.last().unwrap().clone(),
                            Expect::Fallback,
                            1,
                            true,
                        )
                    }
                };
                (stored, ck, h, latest, expect, evals, with_histories)
            }
        };

        let cap = if class == 19 { 1 } else { capacity };
        let (di, df) = twin
            .run_step(
                seq,
                &format!("class{class}"),
                (stored, checkpoint, h, latest, expect, evals, with_histories),
                cap,
            )
            .await;
        sequences += 1;
        incremental += di;
        fallback += df;
    }

    assert!(
        incremental > 0 && fallback > 0,
        "both paths must fire: incremental={incremental} fallback={fallback}"
    );
    eprintln!(
        "differential: sequences={sequences} incremental={incremental} \
         fallback={fallback} class_hits={class_hits:?}"
    );
}

/// Steady-state chain at a realistic width: seed a full 1440-candle window
/// both ways, then append close by close and require identity every step.
/// Also reports the measured per-EVAL wire bytes for the rollout note.
#[tokio::test]
async fn incremental_chain_at_realistic_width() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut twin = Twin::new(raw).await;
    let capacity = 1460usize;
    twin.reference
        .set_history_capacities(&[(twin.series.clone(), capacity)])
        .unwrap();
    twin.candidate
        .set_history_capacities(&[(twin.series.clone(), capacity)])
        .unwrap();

    let mut history = window(BASE, 1440);
    let seed = HashMap::from([(twin.series.clone(), history.clone())]);
    twin.reference
        .save_checkpoints(
            std::slice::from_ref(history.last().unwrap()),
            &seed,
            Some(SAVE_TIMEOUT),
            FlushMode::Full,
        )
        .await
        .unwrap();
    twin.candidate
        .save_checkpoints(
            std::slice::from_ref(history.last().unwrap()),
            &seed,
            Some(SAVE_TIMEOUT),
            FlushMode::Full,
        )
        .await
        .unwrap();
    // Restore-prime-flush, made explicit: the seed full-send heals the side
    // key, and priming pins the steady-state entry (the first tick must go
    // incremental, not decline on a missing attestation).
    assert_eq!(
        twin.candidate
            .prime_side_keys(std::slice::from_ref(&twin.series))
            .await,
        1,
        "chain seed did not prime",
    );

    let mut incr_bytes = 0u64;
    let mut incr_evals = 0usize;
    for step in 0..20 {
        let next = candle(BASE + (1440 + step) as i64 * INTERVAL);
        // Pre-image first: the caller window excludes the incoming latest,
        // exactly what the flush path sends after the latest split.
        let histories = HashMap::from([(twin.series.clone(), history.clone())]);
        twin.reference
            .save_checkpoints(
                std::slice::from_ref(&next),
                &histories,
                Some(SAVE_TIMEOUT),
                FlushMode::Full,
            )
            .await
            .unwrap();
        let summary = twin
            .candidate
            .save_checkpoints_isolated(
                std::slice::from_ref(&next),
                &histories,
                Some(SAVE_TIMEOUT),
                FlushMode::Incremental,
            )
            .await;
        assert!(summary.failed.is_empty(), "step {step}: {summary:?}");
        assert_eq!(summary.incremental, 1, "step {step}: {summary:?}");
        assert_eq!(summary.fallback, 0, "step {step}: {summary:?}");
        assert_eq!(summary.evals, 1, "step {step}: {summary:?}");
        incr_bytes += summary.eval_bytes;
        incr_evals += summary.evals;
        history.push(next.clone());
        if history.len() > capacity {
            history = history[history.len() - capacity..].to_vec();
        }
        let (ref_hist, ref_ck, _) =
            Twin::read_side(&mut twin.raw, &twin.ref_keys.0, &twin.ref_keys.1).await;
        let (new_hist, new_ck, _) =
            Twin::read_side(&mut twin.raw, &twin.new_keys.0, &twin.new_keys.1).await;
        assert_eq!(ref_hist, new_hist, "step {step}: history diverged");
        assert_eq!(ref_ck, new_ck, "step {step}: checkpoint diverged");
        assert_eq!(
            ref_hist.len(),
            (1441 + step).min(capacity),
            "step {step}: width"
        );
    }
    eprintln!(
        "chain1440: steps=20 incremental_evals={incr_evals} \
         avg_wire_bytes={} (full-send ships the whole ~1440-candle window)",
        incr_bytes / (incr_evals.max(1) as u64)
    );
}

/// Decline-heal-steady progression (the N3 fail-safe loop): an unprimed
/// series declines (-1) and heals with one full-send that rewrites the side
/// key, and the very next tick on the advanced inputs goes incremental.
/// No reset between the flushes: the heal must leave the protocol in the
/// steady state, with end states identical to the reference both times.
#[tokio::test]
async fn decline_heals_then_next_tick_goes_incremental() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut twin = Twin::new(raw).await;
    let capacity = 64usize;
    twin.reference
        .set_history_capacities(&[(twin.series.clone(), capacity)])
        .unwrap();
    twin.candidate
        .set_history_capacities(&[(twin.series.clone(), capacity)])
        .unwrap();
    let history = window(BASE, 10);
    let stored = raws(&history);
    twin.reset(&stored, stored.last().map(String::as_str)).await;
    // Deliberately NOT primed: the first touch must decline.
    let latest = candle(BASE + 10 * INTERVAL);
    let histories = HashMap::from([(twin.series.clone(), history.clone())]);
    let first = twin
        .candidate
        .save_checkpoints_isolated(
            std::slice::from_ref(&latest),
            &histories,
            Some(SAVE_TIMEOUT),
            FlushMode::Incremental,
        )
        .await;
    assert!(first.failed.is_empty(), "heal step: {first:?}");
    assert_eq!(
        (first.incremental, first.fallback),
        (0, 1),
        "heal step: {first:?}"
    );
    assert_eq!(first.evals, 2, "heal step: {first:?}");
    twin.reference
        .save_checkpoints(
            std::slice::from_ref(&latest),
            &histories,
            Some(SAVE_TIMEOUT),
            FlushMode::Full,
        )
        .await
        .unwrap();
    let (ref_hist, ref_ck, _) =
        Twin::read_side(&mut twin.raw, &twin.ref_keys.0, &twin.ref_keys.1).await;
    let (new_hist, new_ck, _) =
        Twin::read_side(&mut twin.raw, &twin.new_keys.0, &twin.new_keys.1).await;
    assert_eq!(ref_hist, new_hist, "heal step: history diverged");
    assert_eq!(ref_ck, new_ck, "heal step: checkpoint diverged");
    // The heal rewrote the side key: the next tick proves immediately.
    let mut advanced = history.clone();
    advanced.push(latest.clone());
    let latest2 = candle(BASE + 11 * INTERVAL);
    let histories2 = HashMap::from([(twin.series.clone(), advanced)]);
    let second = twin
        .candidate
        .save_checkpoints_isolated(
            std::slice::from_ref(&latest2),
            &histories2,
            Some(SAVE_TIMEOUT),
            FlushMode::Incremental,
        )
        .await;
    assert!(second.failed.is_empty(), "steady step: {second:?}");
    assert_eq!(
        (second.incremental, second.fallback),
        (1, 0),
        "steady step: {second:?}"
    );
    assert_eq!(second.evals, 1, "steady step: {second:?}");
    twin.reference
        .save_checkpoints(
            std::slice::from_ref(&latest2),
            &histories2,
            Some(SAVE_TIMEOUT),
            FlushMode::Full,
        )
        .await
        .unwrap();
    let (ref_hist2, ref_ck2, _) =
        Twin::read_side(&mut twin.raw, &twin.ref_keys.0, &twin.ref_keys.1).await;
    let (new_hist2, new_ck2, _) =
        Twin::read_side(&mut twin.raw, &twin.new_keys.0, &twin.new_keys.1).await;
    assert_eq!(ref_hist2, new_hist2, "steady step: history diverged");
    assert_eq!(ref_ck2, new_ck2, "steady step: checkpoint diverged");
}

/// Forced-heal cap per tick: with more due series than
/// FORCED_HEAL_CAP_PER_CALL, one flush forces exactly the cap and the rest
/// go incremental. Jitter offsets are zero at a 1-second interval
/// (hash % 1 == 0 for every series), so a short sleep makes every series
/// due deterministically — no timing flakes, just a 1.2 s pause.
#[tokio::test]
async fn forced_heals_are_capped_per_tick() {
    use zenith::stream::checkpoint::FORCED_HEAL_CAP_PER_CALL;

    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let mut raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut store = CandleCheckpointStore::new(raw.clone(), TTL, Namespace::shadow()).unwrap();
    store.set_forced_heal_interval_secs(1).unwrap();
    let count = FORCED_HEAL_CAP_PER_CALL + 1;
    let series: Vec<(String, String)> = (0..count)
        .map(|i| (format!("P{i:03}-USD"), TIMEFRAME.to_string()))
        .collect();
    let caps: Vec<((String, String), usize)> = series.iter().map(|s| (s.clone(), 64)).collect();
    store.set_history_capacities(&caps).unwrap();
    // Per-series candles: series identity comes from the candle itself, so
    // every window below carries its own product id.
    let pcandle = |product: &str, start: i64| {
        let raw = format!(
            "{{\"v\":2,\"s\":{start},\"o\":\"100.1\",\"h\":\"101.2\",\"l\":\"99.9\",\
             \"c\":\"100.5\",\"q\":\"3\",\"n\":4,\"x\":false,\"xn\":0,\"xt\":0}}"
        );
        decode_candle(product, TIMEFRAME, &raw).unwrap()
    };
    // Identical 1-wide stored windows, primed: every series starts steady.
    let mut pipe = redis::pipe();
    for s in &series {
        let hk = store.history_key(&s.0, &s.1).unwrap();
        let ck = store.checkpoint_key(&s.0, &s.1).unwrap();
        let c0_raw = encode_candle(&pcandle(&s.0, BASE)).unwrap();
        pipe.cmd("DEL")
            .arg(&ck)
            .arg(&hk)
            .arg(format!("{hk}:h"))
            .cmd("RPUSH")
            .arg(&hk)
            .arg(c0_raw.clone())
            .cmd("SET")
            .arg(&ck)
            .arg(c0_raw)
            .cmd("EXPIRE")
            .arg(&hk)
            .arg(TTL)
            .cmd("EXPIRE")
            .arg(&ck)
            .arg(TTL);
    }
    pipe.query_async::<()>(&mut raw).await.unwrap();
    assert_eq!(store.prime_side_keys(&series).await, count);
    // Flush 1 appends everywhere (incremental) and schedules every series'
    // forced slot at now + 0.
    let h1: HashMap<(String, String), Vec<ClosedCandle>> = series
        .iter()
        .map(|s| (s.clone(), vec![pcandle(&s.0, BASE)]))
        .collect();
    let latest1: Vec<ClosedCandle> = series
        .iter()
        .map(|s| pcandle(&s.0, BASE + INTERVAL))
        .collect();
    let first = store
        .save_checkpoints_isolated(&latest1, &h1, Some(SAVE_TIMEOUT), FlushMode::Incremental)
        .await;
    assert!(first.failed.is_empty(), "flush 1: {first:?}");
    assert_eq!(first.incremental, count, "flush 1: {first:?}");
    // Past every zero offset: all due series are due on flush 2.
    tokio::time::sleep(std::time::Duration::from_millis(1200)).await;
    let h2: HashMap<(String, String), Vec<ClosedCandle>> = series
        .iter()
        .map(|s| {
            (
                s.clone(),
                vec![pcandle(&s.0, BASE), pcandle(&s.0, BASE + INTERVAL)],
            )
        })
        .collect();
    let latest2: Vec<ClosedCandle> = series
        .iter()
        .map(|s| pcandle(&s.0, BASE + 2 * INTERVAL))
        .collect();
    let second = store
        .save_checkpoints_isolated(&latest2, &h2, Some(SAVE_TIMEOUT), FlushMode::Incremental)
        .await;
    assert!(second.failed.is_empty(), "flush 2: {second:?}");
    assert_eq!(
        second.forced_heals, FORCED_HEAL_CAP_PER_CALL,
        "flush 2: {second:?}"
    );
    assert_eq!(second.incremental, 1, "flush 2: {second:?}");
    assert_eq!(
        second.fallback, FORCED_HEAL_CAP_PER_CALL,
        "flush 2: {second:?}"
    );
    assert_eq!(second.evals, count, "flush 2: {second:?}");
    assert_eq!(second.written.len(), count, "flush 2: {second:?}");
    // Spot-check: a forced series holds exactly the appended window.
    let hk0 = store.history_key(&series[0].0, &series[0].1).unwrap();
    let listed: Vec<String> = redis::cmd("LRANGE")
        .arg(&hk0)
        .arg(0)
        .arg(-1)
        .query_async(&mut raw)
        .await
        .unwrap();
    assert_eq!(
        listed,
        vec![
            encode_candle(&pcandle(&series[0].0, BASE)).unwrap(),
            encode_candle(&pcandle(&series[0].0, BASE + INTERVAL)).unwrap(),
            encode_candle(&pcandle(&series[0].0, BASE + 2 * INTERVAL)).unwrap(),
        ]
    );
}

/// An identical resend must not touch the list: no DEL/RPUSH/LSET/LTRIM.
#[tokio::test]
async fn identical_resend_writes_no_list_commands() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let mut raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut store = CandleCheckpointStore::new(raw.clone(), TTL, Namespace::shadow()).unwrap();
    let series = (PRODUCT.to_string(), TIMEFRAME.to_string());
    store
        .set_history_capacities(&[(series.clone(), 300)])
        .unwrap();
    let history = window(BASE, 300);
    let histories = HashMap::from([(series.clone(), history.clone())]);
    store
        .save_checkpoints(
            std::slice::from_ref(history.last().unwrap()),
            &histories,
            Some(SAVE_TIMEOUT),
            FlushMode::Full,
        )
        .await
        .unwrap();

    let before = cmd_calls(&mut raw).await;
    let summary = store
        .save_checkpoints_isolated(
            std::slice::from_ref(history.last().unwrap()),
            &histories,
            Some(SAVE_TIMEOUT),
            FlushMode::Incremental,
        )
        .await;
    assert!(summary.failed.is_empty(), "{summary:?}");
    assert_eq!(summary.incremental, 1, "{summary:?}");
    let after = cmd_calls(&mut raw).await;
    for cmd in ["rpush", "del", "lset", "ltrim"] {
        assert_eq!(after[cmd] - before[cmd], 0, "identical resend issued {cmd}");
    }
    eprintln!(
        "resend: incremental EVAL bytes={} (window: 300 candles)",
        summary.eval_bytes
    );
}

async fn cmd_calls(raw: &mut redis::aio::MultiplexedConnection) -> HashMap<&'static str, u64> {
    let info: String = redis::cmd("INFO")
        .arg("commandstats")
        .query_async(raw)
        .await
        .unwrap();
    ["rpush", "del", "lset", "ltrim"]
        .into_iter()
        .map(|cmd| {
            let calls = info
                .lines()
                .find(|line| line.starts_with(&format!("cmdstat_{cmd}:")))
                .and_then(|line| {
                    line.split(',')
                        .find_map(|part| part.strip_prefix("calls=").and_then(|v| v.parse().ok()))
                })
                .unwrap_or(0);
            (cmd, calls)
        })
        .collect()
}

/// CPU gate for the O(1) incremental path (P1c C-067).
///
/// Direct EVALs of `save_incremental.lua` (new ARGV discipline: shape id +
/// caller-computed expectations, side key `H:h`) against the legacy
/// full-send `save_history.lua` on a 1460-candle window. Every accepted
/// shape must cost <= 25% of the full-send server CPU *and* <= 500
/// usec/call absolute (the ratio alone would pass if someone later slowed
/// the baseline). Server CPU comes from `INFO commandstats` `cmdstat_eval`
/// deltas over 300 calls/case (C-067 method), so client round-trips and the
/// per-iteration reseeds never pollute the numbers.
///
/// `P1C_CPU_GATE_WINDOW` overrides the width for fast dev loops (e.g. 50);
/// the gate thresholds bind at the default 1460.
const CPU_GATE_CALLS: usize = 300;
const CPU_GATE_MAX_RATIO: f64 = 0.25;
const CPU_GATE_MAX_USEC_PER_CALL: f64 = 500.0;

fn cpu_gate_width() -> usize {
    std::env::var("P1C_CPU_GATE_WINDOW")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(1460)
}

/// Dual length-framed FNV-1a over encoded candles: the caller-computed window
/// hash the new Lua trusts via the side key (test-local twin of the Rust
/// caller; `checkpoint.rs` keeps the real one for slice-2 plumbing).
fn caller_window_hash(entries: &[String]) -> String {
    const BASIS_1: u32 = 0x811C_9DC5;
    const BASIS_2: u32 = 0x1F2B_E47C;
    const PRIME: u32 = 0x0100_0193;
    fn feed(mut hash: u32, bytes: &[u8]) -> u32 {
        for byte in bytes {
            hash = (hash ^ u32::from(*byte)).wrapping_mul(PRIME);
        }
        hash
    }
    let (mut first, mut second) = (BASIS_1, BASIS_2);
    for raw in entries {
        let frame = format!("{}:", raw.len());
        first = feed(feed(first, frame.as_bytes()), raw.as_bytes());
        second = feed(feed(second, frame.as_bytes()), raw.as_bytes());
    }
    format!("{first:08x}{second:08x}")
}

/// `(calls, usec)` of the `eval` commandstat.
async fn eval_counters(raw: &mut redis::aio::MultiplexedConnection) -> (u64, u64) {
    let info: String = redis::cmd("INFO")
        .arg("commandstats")
        .query_async(raw)
        .await
        .unwrap();
    let line = info
        .lines()
        .find(|line| line.starts_with("cmdstat_eval:"))
        .unwrap_or("cmdstat_eval:calls=0,usec=0");
    let (mut calls, mut usec) = (0u64, 0u64);
    for part in line.split(',') {
        if let Some(value) = part.strip_prefix("cmdstat_eval:calls=") {
            calls = value.parse().unwrap_or(0);
        } else if let Some(value) = part.strip_prefix("usec=") {
            usec = value.parse().unwrap_or(0);
        }
    }
    (calls, usec)
}

async fn gate_reset(
    raw: &mut redis::aio::MultiplexedConnection,
    ck: &str,
    hk: &str,
    side: &str,
    stored: &[String],
    checkpoint: &str,
    side_value: &str,
) {
    let mut pipe = redis::pipe();
    pipe.cmd("DEL").arg(ck).arg(hk).arg(side);
    if !stored.is_empty() {
        pipe.cmd("RPUSH").arg(hk).arg(stored);
    }
    pipe.cmd("SET").arg(ck).arg(checkpoint);
    pipe.cmd("SET").arg(side).arg(side_value);
    pipe.query_async::<()>(raw).await.unwrap();
}

async fn incr_eval(
    raw: &mut redis::aio::MultiplexedConnection,
    ck: &str,
    hk: &str,
    argv: &[String],
) -> i64 {
    let mut cmd = redis::cmd("EVAL");
    cmd.arg(include_str!("../src/stream/save_incremental.lua"))
        .arg("2")
        .arg(ck)
        .arg(hk);
    for arg in argv {
        cmd.arg(arg);
    }
    cmd.query_async(raw).await.unwrap()
}

async fn legacy_eval(
    raw: &mut redis::aio::MultiplexedConnection,
    ck: &str,
    hk: &str,
    cap: usize,
    payload: &str,
    history: &[String],
) -> i64 {
    let mut cmd = redis::cmd("EVAL");
    cmd.arg(include_str!("../src/stream/save_history.lua"))
        .arg("2")
        .arg(ck)
        .arg(hk)
        .arg(cap.to_string())
        .arg(TTL.to_string())
        .arg(payload);
    for entry in history {
        cmd.arg(entry);
    }
    cmd.query_async(raw).await.unwrap()
}

async fn read_state(
    raw: &mut redis::aio::MultiplexedConnection,
    ck: &str,
    hk: &str,
    side: &str,
) -> (Vec<String>, Option<String>, Option<String>) {
    redis::pipe()
        .cmd("LRANGE")
        .arg(hk)
        .arg(0)
        .arg(-1)
        .cmd("GET")
        .arg(ck)
        .cmd("GET")
        .arg(side)
        .query_async(raw)
        .await
        .unwrap()
}

#[tokio::test]
async fn incremental_cpu_gate() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => {
            eprintln!(
                "SKIP incremental_cpu_gate: no redis-server on PATH; \
                 the CPU gate needs a real valkey"
            );
            return;
        }
    };
    let width = cpu_gate_width();
    assert!(width >= 2, "CPU-gate window must hold head and tail");
    let cap = width;
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let mut raw = client.get_multiplexed_async_connection().await.unwrap();
    let probe = CandleCheckpointStore::new(raw.clone(), TTL, Namespace::shadow()).unwrap();
    let ck = probe.checkpoint_key(PRODUCT, TIMEFRAME).unwrap();
    let hk = probe.history_key(PRODUCT, TIMEFRAME).unwrap();
    let side = format!("{hk}:h");

    // (shape, stored window, caller window, expected return): the new Lua
    // returns the legacy contract, so shape 3 answers len+1 while the list
    // itself stays at cap.
    let amended_tail =
        encode_candle(&candle_with(BASE + (width as i64 - 1) * INTERVAL, "101.1")).unwrap();
    let cases: Vec<(&str, Vec<ClosedCandle>, Vec<ClosedCandle>, i64)> = vec![
        (
            "1",
            window(BASE, width - 1),
            window(BASE, width),
            width as i64,
        ),
        (
            "3",
            window(BASE - INTERVAL, width),
            window(BASE, width),
            width as i64 + 1,
        ),
        ("2", window(BASE, width), window(BASE, width), width as i64),
        (
            "4",
            window(BASE, width),
            {
                let mut amended = window(BASE, width);
                *amended.last_mut().unwrap() =
                    decode_candle(PRODUCT, TIMEFRAME, &amended_tail).unwrap();
                amended
            },
            width as i64,
        ),
    ];

    for (shape, stored, caller, expected) in &cases {
        let stored_raw = raws(stored);
        let caller_raw = raws(caller);
        let prior_hash = caller_window_hash(&stored_raw);
        let new_hash = caller_window_hash(&caller_raw);
        let head_start = stored.first().unwrap().start.to_string();
        let tail_start = stored.last().unwrap().start.to_string();
        let second_start = if stored.len() > 1 {
            stored[1].start.to_string()
        } else {
            "0".to_string()
        };
        let candle_raw = caller_raw.last().unwrap().clone();
        let argv: Vec<String> = vec![
            shape.to_string(),
            prior_hash.clone(),
            stored.len().to_string(),
            // Every shape proves the head (the script declines resends and
            // amendments over a mismatched head), so the real head travels
            // on all four shapes; only second_start stays "0" off shape 3.
            head_start,
            if *shape == "3" {
                second_start
            } else {
                "0".to_string()
            },
            tail_start,
            candle_raw.clone(),
            new_hash.clone(),
            cap.to_string(),
            TTL.to_string(),
        ];
        let setup_ck = stored_raw.last().unwrap().clone();

        // Correctness first: identical returns and identical end states
        // (list AND checkpoint key) on both paths.
        gate_reset(
            &mut raw,
            &ck,
            &hk,
            &side,
            &stored_raw,
            &setup_ck,
            &prior_hash,
        )
        .await;
        let got_incr: i64 = incr_eval(&mut raw, &ck, &hk, &argv).await;
        let end_incr = read_state(&mut raw, &ck, &hk, &side).await;
        gate_reset(
            &mut raw,
            &ck,
            &hk,
            &side,
            &stored_raw,
            &setup_ck,
            &prior_hash,
        )
        .await;
        let got_full: i64 = legacy_eval(&mut raw, &ck, &hk, cap, &candle_raw, &caller_raw).await;
        let end_full = read_state(&mut raw, &ck, &hk, &side).await;
        assert_eq!(got_incr, *expected, "shape {shape}: incremental return");
        assert_eq!(got_full, *expected, "shape {shape}: legacy return");
        assert_eq!(end_incr.0, end_full.0, "shape {shape}: history diverged");
        assert_eq!(end_incr.1, end_full.1, "shape {shape}: checkpoint diverged");
        assert_eq!(
            end_incr.2,
            Some(new_hash.clone()),
            "shape {shape}: side key"
        );
        let ttls: (i64, i64) = redis::pipe()
            .cmd("TTL")
            .arg(&hk)
            .cmd("TTL")
            .arg(&ck)
            .query_async(&mut raw)
            .await
            .unwrap();
        assert!(ttls.0 > 0 && ttls.1 > 0, "shape {shape}: TTL missing");

        // Timing: 300 measured EVALs per path, reseeded every iteration so
        // each call does the full verify+apply (never a -1 fast path).
        let before = eval_counters(&mut raw).await;
        for _ in 0..CPU_GATE_CALLS {
            gate_reset(
                &mut raw,
                &ck,
                &hk,
                &side,
                &stored_raw,
                &setup_ck,
                &prior_hash,
            )
            .await;
            let _: i64 = incr_eval(&mut raw, &ck, &hk, &argv).await;
        }
        let after_incr = eval_counters(&mut raw).await;
        for _ in 0..CPU_GATE_CALLS {
            gate_reset(
                &mut raw,
                &ck,
                &hk,
                &side,
                &stored_raw,
                &setup_ck,
                &prior_hash,
            )
            .await;
            let _: i64 = legacy_eval(&mut raw, &ck, &hk, cap, &candle_raw, &caller_raw).await;
        }
        let after_full = eval_counters(&mut raw).await;
        assert_eq!(
            after_incr.0 - before.0,
            CPU_GATE_CALLS as u64,
            "shape {shape}: incremental EVAL count"
        );
        assert_eq!(
            after_full.0 - after_incr.0,
            CPU_GATE_CALLS as u64,
            "shape {shape}: legacy EVAL count"
        );
        let incr_usec = (after_incr.1 - before.1) as f64 / CPU_GATE_CALLS as f64;
        let full_usec = (after_full.1 - after_incr.1) as f64 / CPU_GATE_CALLS as f64;
        let ratio = incr_usec / full_usec.max(f64::MIN_POSITIVE);
        eprintln!(
            "cpu_gate shape={shape} width={width} incremental={incr_usec:.1}usec/call \
             legacy={full_usec:.1}usec/call ratio={ratio:.3}"
        );
        assert!(
            ratio <= CPU_GATE_MAX_RATIO,
            "shape {shape}: ratio {ratio:.3} exceeds {CPU_GATE_MAX_RATIO}"
        );
        assert!(
            incr_usec <= CPU_GATE_MAX_USEC_PER_CALL,
            "shape {shape}: {incr_usec:.1}usec/call exceeds {CPU_GATE_MAX_USEC_PER_CALL}"
        );
    }
    eprintln!("cpu_gate: width={width} calls/shape={CPU_GATE_CALLS} verdict=PASS");
}

// ---------------------------------------------------------------------------
// Catch-up (shape 5) + descriptor shape 4: the service flushes whatever closed
// since the last flush, so lag > 1 is the normal case, not the exception.
// ---------------------------------------------------------------------------

type Series = (String, String);

struct Rig {
    store: Store,
    raw: redis::aio::MultiplexedConnection,
    series: Series,
    ck: String,
    hk: String,
    capacity: usize,
    /// The service's in-memory window (what it would flush).
    window: Vec<ClosedCandle>,
    next_start: i64,
}

impl Rig {
    /// Fresh store, a full window seeded through the legacy full-send and
    /// primed exactly like a restore.
    async fn seeded(raw: redis::aio::MultiplexedConnection, capacity: usize, n: usize) -> Self {
        let mut store = CandleCheckpointStore::new(raw.clone(), TTL, Namespace::shadow()).unwrap();
        let series = (PRODUCT.to_string(), TIMEFRAME.to_string());
        store
            .set_history_capacities(&[(series.clone(), capacity)])
            .unwrap();
        let window = window(BASE, n);
        let pre = window[..n - 1].to_vec();
        store
            .save_checkpoints(
                std::slice::from_ref(window.last().unwrap()),
                &HashMap::from([(series.clone(), pre)]),
                Some(SAVE_TIMEOUT),
                FlushMode::Full,
            )
            .await
            .unwrap();
        assert_eq!(
            store.prime_side_keys(std::slice::from_ref(&series)).await,
            1
        );
        let ck = store.checkpoint_key(PRODUCT, TIMEFRAME).unwrap();
        let hk = store.history_key(PRODUCT, TIMEFRAME).unwrap();
        Self {
            store,
            raw,
            series,
            ck,
            hk,
            capacity,
            next_start: BASE + n as i64 * INTERVAL,
            window,
        }
    }

    /// Close `lag` more minutes in memory (a contiguous run), trim to
    /// capacity, and flush once.
    async fn close_and_flush(&mut self, lag: usize) -> CheckpointFlushSummary {
        for _ in 0..lag {
            self.window.push(candle(self.next_start));
            self.next_start += INTERVAL;
        }
        if self.window.len() > self.capacity {
            let cut = self.window.len() - self.capacity;
            self.window.drain(..cut);
        }
        self.flush().await
    }

    async fn flush(&mut self) -> CheckpointFlushSummary {
        let latest = self.window.last().unwrap().clone();
        let pre = self.window[..self.window.len() - 1].to_vec();
        self.store
            .save_checkpoints_isolated(
                std::slice::from_ref(&latest),
                &HashMap::from([(self.series.clone(), pre)]),
                Some(SAVE_TIMEOUT),
                FlushMode::Incremental,
            )
            .await
    }

    async fn assert_stored_equals_window(&mut self, what: &str) {
        let (hist, ck, ttl) = Twin::read_side(&mut self.raw, &self.ck, &self.hk).await;
        assert_eq!(hist, raws(&self.window), "{what}: stored list != window");
        assert_eq!(
            ck,
            Some(encode_candle(self.window.last().unwrap()).unwrap()),
            "{what}: checkpoint != last payload"
        );
        assert!(ttl > 0, "{what}: TTL missing");
    }
}

fn total_diverts(r: DivertReasons) -> u64 {
    r.no_history_key + r.short_history + r.tail_mismatch + r.no_desc + r.shape_none + r.prior_none
}

/// A restored caller window can be a partial suffix even while the Redis
/// list and side-key still attest the full window. The planner should need
/// only the shape's token bytes, except shape 3 also needs the old third
/// candle to advance descriptor geometry.
#[tokio::test]
async fn partial_restored_history_uses_minimum_safe_shape_window() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    for (shape, capacity, retained_pre) in [(1u8, 101usize, 16usize), (3, 100, 98), (4, 100, 15)] {
        let mut raw = client.get_multiplexed_async_connection().await.unwrap();
        redis::cmd("FLUSHALL")
            .query_async::<()>(&mut raw)
            .await
            .unwrap();
        let mut rig = Rig::seeded(raw, capacity, 100).await;
        if shape == 4 {
            let tail_start = rig.window.last().unwrap().start;
            *rig.window.last_mut().unwrap() = candle_with(tail_start, "100.7");
        } else {
            rig.window.push(candle_with(rig.next_start, "100.8"));
            rig.next_start += INTERVAL;
            if rig.window.len() > capacity {
                let trim = rig.window.len() - capacity;
                rig.window.drain(..trim);
            }
        }
        let latest = rig.window.last().unwrap().clone();
        let mut pre = rig.window[..rig.window.len() - 1].to_vec();
        assert!(pre.len() >= retained_pre);
        pre.drain(..pre.len() - retained_pre);
        let histories = HashMap::from([(rig.series.clone(), pre)]);
        let summary = rig
            .store
            .save_checkpoints_isolated(
                std::slice::from_ref(&latest),
                &histories,
                Some(SAVE_TIMEOUT),
                FlushMode::Incremental,
            )
            .await;
        assert_eq!(
            (summary.incremental, summary.fallback),
            (1, 0),
            "shape {shape}: {summary:?} {:?}",
            rig.store.divert_reasons()
        );
        rig.assert_stored_equals_window(&format!("partial shape {shape}"))
            .await;
    }
}

/// Series filled to capacity, then mixed lag 1-4 batches for 4*capacity
/// flushes: every flush is one accepted incremental EVAL (shape 1/3/5), the
/// stored list tracks the retained window exactly, the checkpoint is the last
/// payload, and nothing heals or diverts.
#[tokio::test]
async fn catch_up_chain_at_capacity_never_heals() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    for capacity in [26usize, 32, 48] {
        let mut raw = client.get_multiplexed_async_connection().await.unwrap();
        redis::cmd("FLUSHALL")
            .query_async::<()>(&mut raw)
            .await
            .unwrap();
        let mut rig = Rig::seeded(raw, capacity, capacity).await;
        let mut rng = Rng(RNG_SEED ^ capacity as u64);
        let (mut incremental, mut fallback, mut evals) = (0usize, 0usize, 0usize);
        for step in 0..(4 * capacity) {
            let lag = 1 + rng.below(4) as usize;
            let summary = rig.close_and_flush(lag).await;
            assert!(
                summary.failed.is_empty(),
                "cap {capacity} step {step}: {summary:?}"
            );
            incremental += summary.incremental;
            fallback += summary.fallback;
            evals += summary.evals;
            rig.assert_stored_equals_window(&format!("cap {capacity} step {step} lag {lag}"))
                .await;
        }
        assert_eq!(
            incremental,
            4 * capacity,
            "cap {capacity}: every flush incremental"
        );
        assert_eq!(fallback, 0, "cap {capacity}: zero heals/diverts");
        assert_eq!(evals, 4 * capacity, "cap {capacity}: one EVAL per flush");
        assert!(
            total_diverts(rig.store.divert_reasons()) <= 2,
            "cap {capacity}"
        );
        // The descriptor tracks the stored geometry.
        let d = rig.store.descriptor(&rig.series).unwrap();
        assert_eq!(d.hlen, rig.window.len());
        assert_eq!(d.head, Some(rig.window[0].start));
        assert_eq!(d.second, Some(rig.window[1].start));
        assert_eq!(d.tail, rig.window.last().unwrap().start);
    }
}

/// Below capacity the window grows through shape 5 too (new width is
/// hlen + lag); the descriptor and stored list stay exact.
#[tokio::test]
async fn catch_up_growth_below_capacity() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut rig = Rig::seeded(raw, 60, 20).await;
    for lag in [3usize, 2, 4, 1, 5] {
        let summary = rig.close_and_flush(lag).await;
        assert_eq!(
            (summary.incremental, summary.fallback),
            (1, 0),
            "lag {lag}: {summary:?}"
        );
        rig.assert_stored_equals_window(&format!("lag {lag}")).await;
    }
    assert_eq!(total_diverts(rig.store.divert_reasons()), 0);
}

/// A shape-5 trim can promote a prefix row outside the suffix token into the
/// retained head. The Lua script must compare the full projected edge bytes
/// with the planner's trusted window and heal on mismatch.
#[tokio::test]
async fn corrupt_prefix_promoted_by_shape5_is_healed() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut rig = Rig::seeded(raw, 24, 24).await;

    // Index 2 is outside the 16-entry suffix hash. Preserve its start so the
    // structural head/tail probes and token still pass; only exact bytes show
    // the corruption after a two-close trim promotes it to the new head.
    let corrupt = encode_candle(&candle_with(rig.window[2].start, "101.0")).unwrap();
    redis::cmd("LSET")
        .arg(&rig.hk)
        .arg(2)
        .arg(corrupt)
        .query_async::<()>(&mut rig.raw)
        .await
        .unwrap();

    let summary = rig.close_and_flush(2).await;
    assert!(summary.failed.is_empty(), "{summary:?}");
    assert_eq!(
        (summary.incremental, summary.fallback),
        (0, 1),
        "corrupt projected edge must decline and full-heal: {summary:?}"
    );
    rig.assert_stored_equals_window("shape-5 projected edge corruption")
        .await;
}

/// A flush with no new close (retry) is a same-start shape 4 off the
/// descriptor, then the chain continues.
#[tokio::test]
async fn retry_flush_is_incremental_via_descriptor() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut rig = Rig::seeded(raw, 30, 30).await;
    let first = rig.close_and_flush(3).await;
    assert_eq!((first.incremental, first.fallback), (1, 0), "{first:?}");
    let retry = rig.flush().await;
    assert_eq!((retry.incremental, retry.fallback), (1, 0), "{retry:?}");
    rig.assert_stored_equals_window("retry").await;
    let next = rig.close_and_flush(2).await;
    assert_eq!((next.incremental, next.fallback), (1, 0), "{next:?}");
    rig.assert_stored_equals_window("after retry").await;
    assert_eq!(total_diverts(rig.store.divert_reasons()), 0);
}

/// A one-candle window has an empty pre-image: nothing to prove against,
/// counted as short_history and sent legacy.
#[tokio::test]
async fn empty_pre_image_counts_short_history() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut rig = Rig::seeded(raw, 30, 1).await;
    let cold = rig.flush().await;
    assert_eq!(cold.incremental, 0);
    assert_eq!(rig.store.divert_reasons().short_history, 1);
    rig.assert_stored_equals_window("cold").await;
}

/// Over-bound lag (> capacity - K) diverts to the legacy full-send and still
/// lands exact state; an absent minute inside a catch-up stays incremental.
#[tokio::test]
async fn catch_up_bound_diverts_and_heals_gaps_do_not() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut rig = Rig::seeded(raw, 30, 30).await;
    // lag 15 > 30 - 16 = 14.
    let over = rig.close_and_flush(15).await;
    assert_eq!((over.incremental, over.fallback), (0, 1), "{over:?}");
    assert_eq!(rig.store.divert_reasons().shape_none, 1);
    rig.assert_stored_equals_window("over-bound heal").await;
    // Healed: the chain resumes incrementally.
    let resume = rig.close_and_flush(3).await;
    assert_eq!((resume.incremental, resume.fallback), (1, 0), "{resume:?}");
    rig.assert_stored_equals_window("resume").await;
    // Absent minute inside the missed run: not a divert (sparse series).
    rig.next_start += INTERVAL;
    let gap = rig.close_and_flush(3).await;
    assert_eq!((gap.incremental, gap.fallback), (1, 0), "{gap:?}");
    rig.assert_stored_equals_window("gap append").await;
}

/// A requested full-send (canonical correction) rewrites the window once,
/// including a candle deeper than the token suffix (which the incremental
/// path cannot see by design).
#[tokio::test]
async fn requested_full_send_converges_deep_edits() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut rig = Rig::seeded(raw, 40, 40).await;
    let deep = rig.window[3].start;
    rig.window[3] = candle_with(deep, "100.9");
    let invisible = rig.close_and_flush(1).await;
    assert_eq!(
        invisible.incremental, 1,
        "deep edit is probe-invisible: {invisible:?}"
    );
    rig.store.request_full_send(rig.series.clone());
    let heal = rig.close_and_flush(1).await;
    assert_eq!(
        (heal.incremental, heal.fallback, heal.forced_heals),
        (0, 1, 1),
        "{heal:?}"
    );
    rig.assert_stored_equals_window("requested full-send").await;
}

/// Sparse series (absent candles between closes; ~80% of prod series carry
/// such holes): a gapped single close, a gapped catch-up and a gapped
/// same-start retry all stay incremental, below and at capacity, and the
/// stored list always equals the mirror. Regression for the 17% shadow hit
/// rate (prior_none / shape_none diverts on non-contiguous mirrors).
#[tokio::test]
async fn sparse_series_gaps_stay_incremental() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    for (capacity, n, seed) in [(40usize, 20usize), (30, 30)]
        .into_iter()
        .flat_map(|(c, n)| (0..12u64).map(move |seed| (c, n, seed)))
    {
        let mut raw = client.get_multiplexed_async_connection().await.unwrap();
        redis::cmd("FLUSHALL")
            .query_async::<()>(&mut raw)
            .await
            .unwrap();
        let mut rig = Rig::seeded(raw, capacity, n).await;
        let mut rng = Rng(RNG_SEED ^ capacity as u64 ^ seed.wrapping_mul(0x9E37_79B9_7F4A_7C15));
        for step in 0..(3 * capacity) {
            // 0-3 absent minutes before the run, then a 1-3 candle run with
            // an occasional hole inside it.
            rig.next_start += INTERVAL * rng.below(4) as i64;
            let lag = 1 + rng.below(3) as usize;
            for k in 0..lag {
                if k == 1 && rng.below(2) == 0 {
                    rig.next_start += INTERVAL;
                }
                rig.window.push(candle(rig.next_start));
                rig.next_start += INTERVAL;
            }
            if rig.window.len() > rig.capacity {
                let cut = rig.window.len() - rig.capacity;
                rig.window.drain(..cut);
            }
            let s = rig.flush().await;
            assert_eq!(
                (s.incremental, s.fallback),
                (1, 0),
                "cap {capacity} seed {seed} step {step}: {s:?} {:?}",
                rig.store.divert_reasons()
            );
            rig.assert_stored_equals_window(&format!("cap {capacity} step {step}"))
                .await;
            // Same-start retry with a gap before the tail.
            let retry = rig.flush().await;
            assert_eq!(
                (retry.incremental, retry.fallback),
                (1, 0),
                "cap {capacity} step {step} retry: {retry:?} {:?}",
                rig.store.divert_reasons()
            );
            rig.assert_stored_equals_window(&format!("cap {capacity} step {step} retry"))
                .await;
        }
        // Guarantee a missing interval immediately before the amended tail.
        rig.next_start += INTERVAL;
        rig.window.push(candle(rig.next_start));
        if rig.window.len() > rig.capacity {
            let cut = rig.window.len() - rig.capacity;
            rig.window.drain(..cut);
        }
        let sparse_close = rig.flush().await;
        assert_eq!(
            (sparse_close.incremental, sparse_close.fallback),
            (1, 0),
            "{sparse_close:?}"
        );
        let tail_start = rig.window.last().unwrap().start;
        *rig.window.last_mut().unwrap() = candle_with(tail_start, "100.9");
        let amendment = rig.flush().await;
        assert_eq!(
            (amendment.incremental, amendment.fallback),
            (1, 0),
            "sparse same-start amendment: {amendment:?} {:?}",
            rig.store.divert_reasons()
        );
        rig.assert_stored_equals_window("sparse same-start amendment")
            .await;
        assert_eq!(
            total_diverts(rig.store.divert_reasons()),
            0,
            "cap {capacity} seed {seed}"
        );
    }
}

/// Shape 5 counts actual retained closes after the attested tail, not elapsed
/// minute buckets. A sparse catch-up at capacity must append the two missed
/// rows and incoming candle in one incremental write while preserving exact
/// Redis and descriptor state.
#[tokio::test]
async fn sparse_shape5_catch_up_at_capacity_preserves_exact_state() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    redis::cmd("FLUSHALL")
        .query_async::<()>(&mut raw.clone())
        .await
        .unwrap();
    let capacity = 24;
    let mut rig = Rig::seeded(raw, capacity, capacity).await;
    let initial = rig.window.clone();
    let tail = initial.last().unwrap().start;
    let missed = [candle(tail + 2 * INTERVAL), candle(tail + 4 * INTERVAL)];
    let latest = candle(tail + 5 * INTERVAL);

    // The ring has already discarded the three oldest candles. Redis still
    // contains the original full window and the descriptor attests its tail.
    rig.window = initial[3..].to_vec();
    rig.window.extend(missed.iter().cloned());
    rig.window.push(latest.clone());
    let expected = rig.window.clone();
    let summary = rig.flush().await;

    assert_eq!(
        (summary.incremental, summary.fallback),
        (1, 0),
        "{summary:?}"
    );
    rig.assert_stored_equals_window("sparse capacity catch-up")
        .await;
    let desc = rig.store.descriptor(&rig.series).unwrap();
    assert_eq!(desc.hlen, capacity);
    assert_eq!(desc.head, Some(expected[0].start));
    assert_eq!(desc.second, Some(expected[1].start));
    assert_eq!(desc.tail, expected.last().unwrap().start);
}

/// Unordered retained pre-anchor rows are outside the suffix token, but once
/// the ring evicts its head they would produce unsafe descriptor geometry.
/// Shape 5 must divert and let the full-send path sort and heal the window.
#[tokio::test]
async fn shape5_unordered_retained_pre_anchor_window_diverts_and_heals() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    redis::cmd("FLUSHALL")
        .query_async::<()>(&mut raw.clone())
        .await
        .unwrap();
    let capacity = 24;
    let mut rig = Rig::seeded(raw, capacity, capacity).await;
    let initial = rig.window.clone();
    let tail = initial.last().unwrap().start;
    let mut reordered = initial.clone();
    reordered.swap(3, 4);
    let missed = [candle(tail + 2 * INTERVAL), candle(tail + 4 * INTERVAL)];
    let latest = candle(tail + 5 * INTERVAL);

    // Evict three rows while retaining the swapped pair; the attested tail
    // suffix and the rows after it remain ordered.
    rig.window = reordered[3..].to_vec();
    rig.window.extend(missed.iter().cloned());
    rig.window.push(latest.clone());
    rig.window.sort_by_key(|c| c.start);
    let expected = rig.window.clone();
    // Supply the intentionally unordered pre-image to the planner; `flush`
    // normally slices the ring as-is.
    rig.window = reordered[3..].to_vec();
    rig.window.extend(missed.iter().cloned());
    rig.window.push(latest);
    let summary = rig.flush().await;

    assert_eq!(
        (summary.incremental, summary.fallback),
        (0, 1),
        "{summary:?}"
    );
    rig.window = expected.clone();
    rig.assert_stored_equals_window("unordered pre-anchor full-send heal")
        .await;
}

/// Unordered retained pre-anchor rows are outside the suffix token, but once
/// the ring evicts its head they would produce unsafe descriptor geometry.
/// Shape 5 must divert and let the full-send path sort and heal the window.
#[tokio::test]
async fn shape5_unordered_interior_retained_window_diverts_and_heals() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    redis::cmd("FLUSHALL")
        .query_async::<()>(&mut raw.clone())
        .await
        .unwrap();
    let vectors: serde_json::Value = serde_json::from_str(include_str!(
        "../../parity/stream/shape5_interior_order_vectors.json"
    ))
    .unwrap();
    assert_eq!(
        vectors.as_array().unwrap().len(),
        2,
        "new interior vector added: consume it here, do not let Rust ignore it"
    );
    let vector = &vectors[0];
    let capacity = vector["capacity"].as_u64().unwrap() as usize;
    let initial_count = vector["initial_count"].as_u64().unwrap() as usize;
    let trim = vector["trim"].as_u64().unwrap() as usize;
    let mut rig = Rig::seeded(raw, capacity, initial_count).await;
    let initial = rig.window.clone();
    let tail = initial.last().unwrap().start;
    let mut reordered = initial.clone();
    reordered.swap(
        vector["swap"][0].as_u64().unwrap() as usize,
        vector["swap"][1].as_u64().unwrap() as usize,
    );
    let missed: Vec<_> = vector["missed_offsets"]
        .as_array()
        .unwrap()
        .iter()
        .map(|offset| candle(tail + offset.as_i64().unwrap() * INTERVAL))
        .collect();
    let latest = candle(tail + vector["latest_offset"].as_i64().unwrap() * INTERVAL);

    // Evict three rows while retaining the swapped interior pair. The projected
    // head/second and the attested 16-row tail suffix remain unchanged.
    //
    // Interiority: the swapped pair sits behind the head/second pair and
    // outside the TOKEN_SUFFIX_LEN tail suffix, so the disorder is genuinely
    // interior and the projected edges are untouched.
    assert!(
        initial.windows(2).all(|pair| pair[0].start < pair[1].start),
        "precondition: the seeded window is ordered"
    );
    {
        let swap0 = vector["swap"][0].as_u64().unwrap() as usize;
        let swap1 = vector["swap"][1].as_u64().unwrap() as usize;
        assert!(swap0 >= 2, "swap must sit behind the head/second pair");
        assert!(
            swap1 < initial.len() - TOKEN_SUFFIX_LEN,
            "swap must sit outside the attested tail suffix"
        );
    }
    rig.window = reordered[trim..].to_vec();
    rig.window.extend(missed.iter().cloned());
    rig.window.push(latest.clone());
    rig.window.sort_by_key(|c| c.start);
    let expected = rig.window.clone();
    // Supply the intentionally unordered pre-image to the planner; `flush`
    // normally slices the ring as-is.
    rig.window = reordered[trim..].to_vec();
    rig.window.extend(missed.iter().cloned());
    rig.window.push(latest);
    let reasons_before = rig.store.divert_reasons();
    let summary = rig.flush().await;

    assert_eq!(
        (summary.incremental, summary.fallback),
        (
            vector["incremental"].as_u64().unwrap() as usize,
            vector["fallback"].as_u64().unwrap() as usize
        ),
        "{summary:?}"
    );
    // The divert must come from the new unordered-retained-prefix path, not
    // any other decline: exactly one divert, bucketed prior_none.
    let reasons = rig.store.divert_reasons();
    assert_eq!(
        reasons.prior_none - reasons_before.prior_none,
        1,
        "expected the unordered-prefix divert, got {reasons:?} (was {reasons_before:?})"
    );
    assert_eq!(
        total_diverts(reasons) - total_diverts(reasons_before),
        1,
        "exactly one divert expected, got {reasons:?} (was {reasons_before:?})"
    );
    rig.window = expected.clone();
    rig.assert_stored_equals_window("unordered interior full-send heal")
        .await;
    // Mirror the Python side: the healed descriptor must attest the sorted
    // geometry, not just the stored bytes.
    let desc = rig.store.descriptor(&rig.series).unwrap();
    assert_eq!(desc.head, Some(expected[0].start), "descriptor head");
    assert_eq!(desc.second, Some(expected[1].start), "descriptor second");
    assert_eq!(desc.tail, expected.last().unwrap().start, "descriptor tail");
}

/// Unordered interior rows outside the suffix token must also divert when
/// the projected window grows without eviction.
#[tokio::test]
async fn shape5_unordered_interior_without_eviction_diverts_and_heals() {
    let server = match try_start_redis() {
        Some(server) => server,
        None => return,
    };
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let raw = client.get_multiplexed_async_connection().await.unwrap();
    redis::cmd("FLUSHALL")
        .query_async::<()>(&mut raw.clone())
        .await
        .unwrap();
    let vectors: serde_json::Value = serde_json::from_str(include_str!(
        "../../parity/stream/shape5_interior_order_vectors.json"
    ))
    .unwrap();
    assert_eq!(
        vectors.as_array().unwrap().len(),
        2,
        "new interior vector added: consume it here, do not let Rust ignore it"
    );
    let vector = &vectors[1];
    let capacity = vector["capacity"].as_u64().unwrap() as usize;
    let initial_count = vector["initial_count"].as_u64().unwrap() as usize;
    let trim = vector["trim"].as_u64().unwrap() as usize;
    let mut rig = Rig::seeded(raw, capacity, initial_count).await;
    let initial = rig.window.clone();
    let tail = initial.last().unwrap().start;
    let mut reordered = initial.clone();
    reordered.swap(
        vector["swap"][0].as_u64().unwrap() as usize,
        vector["swap"][1].as_u64().unwrap() as usize,
    );
    let missed: Vec<_> = vector["missed_offsets"]
        .as_array()
        .unwrap()
        .iter()
        .map(|offset| candle(tail + offset.as_i64().unwrap() * INTERVAL))
        .collect();
    let latest = candle(tail + vector["latest_offset"].as_i64().unwrap() * INTERVAL);

    // The projected head/second and 16-row tail suffix stay unchanged;
    // the three new closes fit without eviction.
    //
    // Interiority: the swapped pair sits behind the head/second pair and
    // outside the TOKEN_SUFFIX_LEN tail suffix, so the disorder is genuinely
    // interior and the projected edges are untouched.
    assert!(
        initial.windows(2).all(|pair| pair[0].start < pair[1].start),
        "precondition: the seeded window is ordered"
    );
    {
        let swap0 = vector["swap"][0].as_u64().unwrap() as usize;
        let swap1 = vector["swap"][1].as_u64().unwrap() as usize;
        assert!(swap0 >= 2, "swap must sit behind the head/second pair");
        assert!(
            swap1 < initial.len() - TOKEN_SUFFIX_LEN,
            "swap must sit outside the attested tail suffix"
        );
    }
    rig.window = reordered[trim..].to_vec();
    rig.window.extend(missed.iter().cloned());
    rig.window.push(latest.clone());
    rig.window.sort_by_key(|c| c.start);
    let expected = rig.window.clone();
    // Supply the intentionally unordered pre-image to the planner; `flush`
    // normally slices the ring as-is.
    rig.window = reordered[trim..].to_vec();
    rig.window.extend(missed.iter().cloned());
    rig.window.push(latest);
    let reasons_before = rig.store.divert_reasons();
    let summary = rig.flush().await;

    assert_eq!(
        (summary.incremental, summary.fallback),
        (
            vector["incremental"].as_u64().unwrap() as usize,
            vector["fallback"].as_u64().unwrap() as usize
        ),
        "{summary:?}"
    );
    // The divert must come from the new unordered-retained-prefix path, not
    // any other decline: exactly one divert, bucketed prior_none.
    let reasons = rig.store.divert_reasons();
    assert_eq!(
        reasons.prior_none - reasons_before.prior_none,
        1,
        "expected the unordered-prefix divert, got {reasons:?} (was {reasons_before:?})"
    );
    assert_eq!(
        total_diverts(reasons) - total_diverts(reasons_before),
        1,
        "exactly one divert expected, got {reasons:?} (was {reasons_before:?})"
    );
    rig.window = expected.clone();
    rig.assert_stored_equals_window("unordered interior without eviction heal")
        .await;
    // Mirror the Python side: the healed descriptor must attest the sorted
    // geometry, not just the stored bytes.
    let desc = rig.store.descriptor(&rig.series).unwrap();
    assert_eq!(desc.head, Some(expected[0].start), "descriptor head");
    assert_eq!(desc.second, Some(expected[1].start), "descriptor second");
    assert_eq!(desc.tail, expected.last().unwrap().start, "descriptor tail");
}
