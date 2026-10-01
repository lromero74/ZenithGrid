//! Port of market_stream/candle_builder.py (OneMinuteCandleBuilder).

use std::cmp::{Ordering, Reverse};
use std::collections::{BTreeMap, BinaryHeap, HashMap, HashSet, VecDeque};

use chrono::{DateTime, Utc};
use rust_decimal::Decimal;

use super::models::{ClosedCandle, TradeEvent, ts};

pub const ONE_MINUTE_SECONDS: i64 = 60;

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TradeIngestResult {
    pub accepted: bool,
    pub duplicate: bool,
    pub late_after_close: bool,
    pub future_skew: bool,
    pub bucket_start: i64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct RepairEvent {
    pub product_id: String,
    pub trade_id: String,
    pub bucket_start: i64,
    pub event_time: DateTime<Utc>,
    pub reason: &'static str,
}

/// Python sort key: (event_time, (0, int(trade_id)) | (1, trade_id)).
fn trade_order(a: &TradeEvent, b: &TradeEvent) -> Ordering {
    let key = |t: &TradeEvent| -> (i64, u32, Result<i128, String>) {
        let id = t.trade_id.parse::<i128>().map_err(|_| t.trade_id.clone());
        (
            t.event_time.timestamp(),
            t.event_time.timestamp_subsec_micros(),
            id,
        )
    };
    let (ka, kb) = (key(a), key(b));
    (ka.0, ka.1)
        .cmp(&(kb.0, kb.1))
        .then_with(|| match (&ka.2, &kb.2) {
            (Ok(x), Ok(y)) => x.cmp(y),
            (Ok(_), Err(_)) => Ordering::Less,
            (Err(_), Ok(_)) => Ordering::Greater,
            (Err(x), Err(y)) => x.cmp(y),
        })
}

fn close_bucket(
    product_id: &str,
    start: i64,
    trades: &HashMap<String, TradeEvent>,
) -> ClosedCandle {
    let mut ordered: Vec<&TradeEvent> = trades.values().collect();
    ordered.sort_by(|a, b| trade_order(a, b));
    // Python max()/min() keep the FIRST extreme (matters for "1.0" vs "1.00").
    let mut high = ordered[0].price;
    let mut low = ordered[0].price;
    let mut volume = Decimal::ZERO;
    for t in &ordered {
        if t.price > high {
            high = t.price;
        }
        if t.price < low {
            low = t.price;
        }
        volume += t.size;
    }
    ClosedCandle {
        product_id: product_id.to_string(),
        timeframe: "ONE_MINUTE".into(),
        start,
        open: ordered[0].price,
        high,
        low,
        close: ordered[ordered.len() - 1].price,
        volume,
        trade_count: ordered.len() as i64,
        synthetic: false,
        synthetic_count: 0,
        synthetic_total: 0,
    }
}

/// Heap entry ordered like Python's `(expires_at, (product_id, start))` tuple.
struct Expiry(f64, (String, i64));
impl PartialEq for Expiry {
    fn eq(&self, o: &Self) -> bool {
        self.cmp(o) == Ordering::Equal
    }
}
impl Eq for Expiry {}
impl PartialOrd for Expiry {
    fn partial_cmp(&self, o: &Self) -> Option<Ordering> {
        Some(self.cmp(o))
    }
}
impl Ord for Expiry {
    fn cmp(&self, o: &Self) -> Ordering {
        self.0.total_cmp(&o.0).then_with(|| self.1.cmp(&o.1))
    }
}

pub struct OneMinuteCandleBuilder {
    pub allowed_lateness_seconds: f64,
    pub close_settle_delay_seconds: f64,
    pub dedup_window_size: usize,
    pub closed_dedup_retention_seconds: f64,
    pub max_closed_dedup_trade_ids: usize,
    pub max_future_skew_seconds: f64,
    pub duplicate_count: u64,
    pub late_after_close_count: u64,
    pub late_published_source_timely_count: u64,
    pub late_published_source_late_count: u64,
    pub max_late_source_overage_seconds: f64,
    pub late_deadline_count: u64,
    pub closed_dedup_capacity_evictions: u64,
    buckets: BTreeMap<(String, i64), HashMap<String, TradeEvent>>,
    min_preview_deadline: Option<f64>,
    recent_ids: HashMap<String, HashSet<String>>,
    recent_order: HashMap<String, VecDeque<String>>,
    last_closed_start: HashMap<String, i64>,
    closed_bucket_ids: HashMap<(String, i64), (f64, HashSet<String>)>,
    closed_bucket_expiry: BinaryHeap<Reverse<Expiry>>,
    closed_dedup_trade_id_count: usize,
    repair_events: VecDeque<RepairEvent>,
}

impl OneMinuteCandleBuilder {
    pub fn new(allowed_lateness_seconds: f64) -> Self {
        Self::with_settle_delay(allowed_lateness_seconds, 0.0)
    }

    pub fn with_settle_delay(
        allowed_lateness_seconds: f64,
        close_settle_delay_seconds: f64,
    ) -> Self {
        OneMinuteCandleBuilder {
            allowed_lateness_seconds,
            close_settle_delay_seconds,
            dedup_window_size: 10_000,
            closed_dedup_retention_seconds: 3600.0,
            max_closed_dedup_trade_ids: 1_000_000,
            max_future_skew_seconds: 5.0,
            duplicate_count: 0,
            late_after_close_count: 0,
            late_published_source_timely_count: 0,
            late_published_source_late_count: 0,
            max_late_source_overage_seconds: 0.0,
            late_deadline_count: 0,
            closed_dedup_capacity_evictions: 0,
            buckets: BTreeMap::new(),
            min_preview_deadline: None,
            recent_ids: HashMap::new(),
            recent_order: HashMap::new(),
            last_closed_start: HashMap::new(),
            closed_bucket_ids: HashMap::new(),
            closed_bucket_expiry: BinaryHeap::new(),
            closed_dedup_trade_id_count: 0,
            repair_events: VecDeque::new(),
        }
    }

    pub fn final_close_deadline(&self, bucket_start: i64) -> f64 {
        bucket_start as f64
            + ONE_MINUTE_SECONDS as f64
            + self.allowed_lateness_seconds
            + self.close_settle_delay_seconds
    }

    fn push_repair(&mut self, e: RepairEvent) {
        if self.repair_events.len() == self.dedup_window_size {
            self.repair_events.pop_front();
        }
        self.repair_events.push_back(e);
    }

    pub fn ingest_trade(
        &mut self,
        trade: TradeEvent,
        received_at: &DateTime<Utc>,
        source_published_at: Option<&DateTime<Utc>>,
    ) -> TradeIngestResult {
        let bucket_start = ((ts(&trade.event_time) / 60.0).floor() as i64) * ONE_MINUTE_SECONDS;
        let r = |a, d, l, f| TradeIngestResult {
            accepted: a,
            duplicate: d,
            late_after_close: l,
            future_skew: f,
            bucket_start,
        };
        if trade.snapshot {
            return r(false, false, false, false);
        }
        let key = (trade.product_id.clone(), bucket_start);
        self.expire_closed_dedup(ts(received_at));
        let dup = self
            .recent_ids
            .get(&trade.product_id)
            .is_some_and(|s| s.contains(&trade.trade_id))
            || self
                .buckets
                .get(&key)
                .is_some_and(|b| b.contains_key(&trade.trade_id))
            || self
                .closed_bucket_ids
                .get(&key)
                .is_some_and(|(_, ids)| ids.contains(&trade.trade_id));
        if dup {
            self.duplicate_count += 1;
            return r(false, true, false, false);
        }
        if ts(&trade.event_time) > ts(received_at) + self.max_future_skew_seconds {
            self.remember_trade_id(&trade.product_id, &trade.trade_id);
            self.push_repair(RepairEvent {
                product_id: trade.product_id.clone(),
                trade_id: trade.trade_id.clone(),
                bucket_start,
                event_time: trade.event_time,
                reason: "future_skew",
            });
            return r(false, false, false, true);
        }
        let deadline = self.final_close_deadline(bucket_start);
        // min(received_at, max(event_time, source_published_at or received_at))
        let src = source_published_at.unwrap_or(received_at);
        let latest = if trade.event_time > *src {
            trade.event_time
        } else {
            *src
        };
        let observed = if *received_at < latest {
            *received_at
        } else {
            latest
        };
        self.remember_trade_id(&trade.product_id, &trade.trade_id);
        let published =
            bucket_start <= *self.last_closed_start.get(&trade.product_id).unwrap_or(&-1);
        let source_late = ts(&observed) >= deadline;
        if published || source_late {
            self.late_after_close_count += 1;
            if published {
                if source_late {
                    self.late_published_source_late_count += 1;
                    self.max_late_source_overage_seconds = self
                        .max_late_source_overage_seconds
                        .max(ts(&observed) - deadline);
                } else {
                    self.late_published_source_timely_count += 1;
                }
            } else {
                self.late_deadline_count += 1;
            }
            self.push_repair(RepairEvent {
                product_id: trade.product_id.clone(),
                trade_id: trade.trade_id.clone(),
                bucket_start,
                event_time: trade.event_time,
                reason: "late_after_close",
            });
            return r(false, false, true, false);
        }
        if !self.buckets.contains_key(&key) {
            let d = bucket_start as f64 + ONE_MINUTE_SECONDS as f64 + self.allowed_lateness_seconds;
            if self.min_preview_deadline.is_none_or(|m| d < m) {
                self.min_preview_deadline = Some(d);
            }
        }
        self.buckets
            .entry(key)
            .or_default()
            .insert(trade.trade_id.clone(), trade);
        r(true, false, false, false)
    }

    /// close_ready: finalize every bucket past its close deadline (optionally
    /// only for `product_ids`), in (product, start) order.
    pub fn close_ready(
        &mut self,
        now: &DateTime<Utc>,
        product_ids: Option<&HashSet<String>>,
    ) -> Vec<ClosedCandle> {
        let now_epoch = ts(now);
        if self.min_preview_deadline.is_some_and(|m| now_epoch < m) {
            return Vec::new();
        }
        let ready: Vec<(String, i64)> = self
            .buckets
            .keys()
            .filter(|k| {
                self.final_close_deadline(k.1) <= now_epoch
                    && product_ids.is_none_or(|p| p.contains(&k.0))
            })
            .cloned()
            .collect();
        let mut closed = Vec::with_capacity(ready.len());
        for key in &ready {
            let trades = self.buckets.remove(key).expect("ready bucket");
            closed.push(close_bucket(&key.0, key.1, &trades));
            let last = self.last_closed_start.entry(key.0.clone()).or_insert(-1);
            *last = (*last).max(key.1);
            let expires_at = self.final_close_deadline(key.1) + self.closed_dedup_retention_seconds;
            let ids: HashSet<String> = trades.into_keys().collect();
            self.closed_dedup_trade_id_count += ids.len();
            self.closed_bucket_ids
                .insert(key.clone(), (expires_at, ids));
            self.closed_bucket_expiry
                .push(Reverse(Expiry(expires_at, key.clone())));
            self.enforce_closed_dedup_capacity();
        }
        if !ready.is_empty() {
            let offset = ONE_MINUTE_SECONDS as f64 + self.allowed_lateness_seconds;
            self.min_preview_deadline = self
                .buckets
                .keys()
                .map(|k| k.1 as f64 + offset)
                .reduce(f64::min);
        }
        closed
    }

    /// preview_ready: SLA-timely snapshots of open buckets (past lateness,
    /// before the settle delay) without closing them.
    pub fn preview_ready(
        &self,
        now: &DateTime<Utc>,
        product_ids: Option<&HashSet<String>>,
    ) -> Vec<ClosedCandle> {
        let now_epoch = ts(now);
        if self.min_preview_deadline.is_some_and(|m| now_epoch < m) {
            return Vec::new();
        }
        let offset = ONE_MINUTE_SECONDS as f64 + self.allowed_lateness_seconds;
        self.buckets
            .iter()
            .filter(|(k, _)| {
                k.1 as f64 + offset <= now_epoch && product_ids.is_none_or(|p| p.contains(&k.0))
            })
            .map(|(k, trades)| close_bucket(&k.0, k.1, trades))
            .collect()
    }

    /// restore_closed: remember a restored close so older trades count as late.
    pub fn restore_closed(&mut self, candle: &ClosedCandle) -> Result<(), String> {
        if candle.timeframe != "ONE_MINUTE" || candle.start % ONE_MINUTE_SECONDS != 0 {
            return Err("restored candle must be an aligned one-minute candle".into());
        }
        let last = self
            .last_closed_start
            .entry(candle.product_id.clone())
            .or_insert(-1);
        *last = (*last).max(candle.start);
        Ok(())
    }

    pub fn quarantine_open(&mut self, product_ids: &HashSet<String>) -> Vec<(String, i64)> {
        let keys: Vec<(String, i64)> = self
            .buckets
            .keys()
            .filter(|k| product_ids.contains(&k.0))
            .cloned()
            .collect();
        self.quarantine_buckets(keys)
    }

    /// Drop only the specified open buckets, returned sorted.
    pub fn quarantine_buckets(
        &mut self,
        buckets: impl IntoIterator<Item = (String, i64)>,
    ) -> Vec<(String, i64)> {
        let mut matching: Vec<(String, i64)> = buckets
            .into_iter()
            .filter(|k| self.buckets.contains_key(k))
            .collect::<std::collections::BTreeSet<_>>()
            .into_iter()
            .collect();
        matching.sort();
        for key in &matching {
            self.buckets.remove(key);
        }
        matching
    }

    pub fn remove_products(&mut self, product_ids: &HashSet<String>) {
        self.buckets.retain(|k, _| !product_ids.contains(&k.0));
        let mut dropped = 0;
        self.closed_bucket_ids.retain(|k, (_, ids)| {
            let keep = !product_ids.contains(&k.0);
            if !keep {
                dropped += ids.len();
            }
            keep
        });
        self.closed_dedup_trade_id_count -= dropped;
        self.closed_bucket_expiry
            .retain(|Reverse(Expiry(_, k))| !product_ids.contains(&k.0));
        for p in product_ids {
            self.recent_ids.remove(p);
            self.recent_order.remove(p);
            self.last_closed_start.remove(p);
        }
        self.repair_events
            .retain(|e| !product_ids.contains(&e.product_id));
    }

    pub fn drain_repair_events(&mut self) -> Vec<RepairEvent> {
        self.repair_events.drain(..).collect()
    }

    fn remember_trade_id(&mut self, product_id: &str, trade_id: &str) {
        let ids = self.recent_ids.entry(product_id.to_string()).or_default();
        let order = self.recent_order.entry(product_id.to_string()).or_default();
        ids.insert(trade_id.to_string());
        order.push_back(trade_id.to_string());
        while order.len() > self.dedup_window_size {
            if let Some(old) = order.pop_front() {
                ids.remove(&old);
            }
        }
    }

    fn expire_closed_dedup(&mut self, received_at_epoch: f64) {
        while self
            .closed_bucket_expiry
            .peek()
            .is_some_and(|Reverse(e)| received_at_epoch > e.0)
        {
            let Reverse(Expiry(expires_at, key)) = self.closed_bucket_expiry.pop().expect("peeked");
            if self
                .closed_bucket_ids
                .get(&key)
                .is_some_and(|c| c.0 == expires_at)
            {
                let (_, ids) = self.closed_bucket_ids.remove(&key).expect("present");
                self.closed_dedup_trade_id_count -= ids.len();
            }
        }
    }

    fn enforce_closed_dedup_capacity(&mut self) {
        while self.closed_dedup_trade_id_count > self.max_closed_dedup_trade_ids {
            let Some(Reverse(Expiry(expires_at, key))) = self.closed_bucket_expiry.pop() else {
                break;
            };
            if !self
                .closed_bucket_ids
                .get(&key)
                .is_some_and(|c| c.0 == expires_at)
            {
                continue;
            }
            let (_, ids) = self.closed_bucket_ids.remove(&key).expect("present");
            self.closed_dedup_trade_id_count -= ids.len();
            self.closed_dedup_capacity_evictions += 1;
        }
    }

    pub fn closed_dedup_trade_ids(&self) -> usize {
        self.closed_dedup_trade_id_count
    }
}
