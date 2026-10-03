//! Close feed: an ordered Redis Stream of every store mutation the Python
//! pipeline would apply for evaluation (docs/STREAM_CUTOVER_PLAN.md,
//! "Contract to build" #1). Field names are a fixed contract with the
//! Python consumer.
//!
//! Entries are queued in mutation order (sequence assigned at queue time) and
//! appended in one pipeline per flush, off the frame-handling path. A failed
//! flush drops its batch and is counted: the resulting `seq` gap is what
//! tells the consumer it lost entries, so the feed never retries (a retried
//! half-applied pipeline would duplicate entries).

use std::collections::HashSet;

use redis::aio::ConnectionLike;

use super::checkpoint::{Namespace, encode_candle};
use super::models::ClosedCandle;

pub const FEED_VERSION: &str = "1";
pub const MAXLEN: usize = 200_000;
/// Bound on queued-but-unflushed entries (a Redis outage must not grow memory).
pub const MAX_PENDING: usize = 50_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FeedKind {
    /// A live candle closed into the store.
    Close,
    /// A stored candle was replaced (canonical finalization / repair).
    Amend,
}

impl FeedKind {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Close => "close",
            Self::Amend => "amend",
        }
    }
}

impl Namespace {
    /// `{prefix}:closes`, the prefix being the history namespace without its
    /// `:candle-history` suffix (`zenith:market-stream-rs:candle-history` ->
    /// `zenith:market-stream-rs:closes`).
    pub fn closes_key(&self) -> String {
        let prefix = self
            .history
            .strip_suffix(":candle-history")
            .unwrap_or(&self.history);
        format!("{prefix}:closes")
    }
}

/// One queued entry: everything after `seq` is already encoded.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FeedEntry {
    pub seq: u64,
    pub kind: FeedKind,
    pub product: String,
    pub timeframe: String,
    pub candle: String,
}

#[derive(Debug)]
pub struct CloseFeed {
    key: String,
    gen_id: String,
    enabled: bool,
    next_seq: u64,
    pending: Vec<FeedEntry>,
    pub appended: u64,
    pub failures: u64,
    pub last_seq: u64,
}

impl CloseFeed {
    pub fn new(namespace: &Namespace, gen_id: String, enabled: bool) -> Self {
        Self {
            key: namespace.closes_key(),
            gen_id,
            enabled,
            next_seq: 1,
            pending: Vec::new(),
            appended: 0,
            failures: 0,
            last_seq: 0,
        }
    }

    pub fn enabled(&self) -> bool {
        self.enabled
    }

    pub fn key(&self) -> &str {
        &self.key
    }

    /// Queue one mutation. `seq` is consumed only by an entry that is queued
    /// (an unencodable candle is counted and skipped without burning a seq).
    pub fn push(&mut self, kind: FeedKind, candle: &ClosedCandle) {
        if !self.enabled {
            return;
        }
        if self.pending.len() >= MAX_PENDING {
            self.failures += 1;
            return;
        }
        let Ok(encoded) = encode_candle(candle) else {
            self.failures += 1;
            return;
        };
        self.pending.push(FeedEntry {
            seq: self.next_seq,
            kind,
            product: candle.product_id.clone(),
            timeframe: candle.timeframe.clone(),
            candle: encoded,
        });
        self.next_seq += 1;
    }

    pub fn push_all(&mut self, kind: FeedKind, candles: &[ClosedCandle]) {
        for c in candles {
            self.push(kind, c);
        }
    }

    pub fn pending_len(&self) -> usize {
        self.pending.len()
    }

    /// Append everything queued, in order, as one pipeline. Never errors:
    /// a failure drops the batch and counts it.
    pub async fn flush<C: ConnectionLike>(&mut self, conn: &mut C) {
        let all: HashSet<(String, String)> = self
            .pending
            .iter()
            .map(|e| (e.product.clone(), e.timeframe.clone()))
            .collect();
        self.flush_ready(conn, &all).await;
    }

    /// Like `flush`, but releases only the longest queue prefix whose series
    /// are in `committed` (their candle-history write is already durable): a
    /// feed entry must never be ahead of its history. Order is preserved; the
    /// rest waits for a later flush.
    pub async fn flush_ready<C: ConnectionLike>(
        &mut self,
        conn: &mut C,
        committed: &HashSet<(String, String)>,
    ) {
        let n = self
            .pending
            .iter()
            .take_while(|e| committed.contains(&(e.product.clone(), e.timeframe.clone())))
            .count();
        if n == 0 {
            return;
        }
        let batch: Vec<FeedEntry> = self.pending.drain(..n).collect();
        let mut pipe = redis::pipe();
        for e in &batch {
            pipe.cmd("XADD")
                .arg(&self.key)
                .arg("MAXLEN")
                .arg("~")
                .arg(MAXLEN)
                .arg("*")
                .arg("v")
                .arg(FEED_VERSION)
                .arg("kind")
                .arg(e.kind.as_str())
                .arg("product")
                .arg(&e.product)
                .arg("timeframe")
                .arg(&e.timeframe)
                .arg("candle")
                .arg(&e.candle)
                .arg("gen")
                .arg(&self.gen_id)
                .arg("seq")
                .arg(e.seq)
                .ignore();
        }
        let result: redis::RedisResult<()> = pipe.query_async(conn).await;
        match result {
            Ok(()) => {
                self.appended += batch.len() as u64;
                self.last_seq = batch.last().map_or(self.last_seq, |e| e.seq);
            }
            Err(e) => {
                tracing::warn!("close feed append failed ({} entries): {e}", batch.len());
                self.failures += batch.len() as u64;
            }
        }
    }
}

/// Candles a repair introduced or changed: starts absent from `before` (filled
/// holes) or whose content differs, in `after`'s (oldest-first) order.
pub fn repair_amends(before: &[ClosedCandle], after: &[ClosedCandle]) -> Vec<ClosedCandle> {
    let old: std::collections::HashMap<i64, &ClosedCandle> =
        before.iter().map(|c| (c.start, c)).collect();
    after
        .iter()
        .filter(|c| old.get(&c.start).is_none_or(|o| *o != *c))
        .cloned()
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn closes_key_derives_from_history_namespace() {
        assert_eq!(
            Namespace::shadow().closes_key(),
            "zenith:market-stream-rs:closes"
        );
        assert_eq!(
            Namespace::python().closes_key(),
            "zenith:market-stream:closes"
        );
    }
}
