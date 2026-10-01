//! Per-source coverage guards of the Python stream supervisor, ported as one
//! pure state machine that returns the pipeline actions to take:
//! subscription confirmation + sequence gaps (health.StreamHealthTracker),
//! first observation of uncovered products
//! (source_subscriptions.begin_uncovered_observation), and snapshot / startup
//! first-live minute quarantine with alternate-source confirmation
//! (supervisor_trade_gaps.StreamTradeGapMixin). Call order mirrors
//! supervisor_runtime._run_shard.
//!
//! Why it matters: without it a (re)connecting source publishes a minute it
//! only saw part of as if it were complete.

use std::collections::{BTreeSet, HashMap, HashSet};

use chrono::{DateTime, Utc};

use super::models::ts;
use super::protocol::Parsed;
use crate::pyfmt::py_floordiv;

pub type SourceKey = (i64, i64);

/// A pipeline call the caller must make, in order.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum GuardAction {
    BeginObservation {
        products: Vec<String>,
        restart: bool,
        planned_restart: bool,
    },
    QuarantineBuckets {
        buckets: Vec<(String, i64)>,
        restart: bool,
    },
    QuarantineProducts {
        products: Vec<String>,
        reconnect_recovery: bool,
    },
}

fn minute(dt: &DateTime<Utc>) -> i64 {
    py_floordiv(ts(dt), 60.0) as i64 * 60
}

#[derive(Debug, Default)]
pub struct SourceGuard {
    pub sequence_gaps: u64,
    pub out_of_order_messages: u64,
    requested: HashMap<SourceKey, HashSet<String>>,
    confirmed: HashMap<SourceKey, HashSet<String>>,
    last_sequence: HashMap<SourceKey, i64>,
    observed_products: HashSet<String>,
    ever_observed_products: HashSet<String>,
    first_live_buckets: HashMap<SourceKey, HashMap<String, i64>>,
    startup_first_live_products: HashSet<String>,
    snapshot_quarantine: HashSet<(SourceKey, String, i64)>,
    active: HashSet<SourceKey>,
    source_products: HashMap<SourceKey, HashSet<String>>,
}

impl SourceGuard {
    /// Service start: every product's first live minute is quarantined once.
    pub fn startup(&mut self, products: &[String]) {
        self.startup_first_live_products = products.iter().cloned().collect();
    }

    /// Products no active source has confirmed (health.products_without_confirmation).
    fn without_confirmation<'a>(
        &self,
        products: impl IntoIterator<Item = &'a String>,
    ) -> Vec<String> {
        let confirmed: HashSet<&String> = self.confirmed.values().flatten().collect();
        let out: BTreeSet<String> = products
            .into_iter()
            .filter(|p| !confirmed.contains(p))
            .cloned()
            .collect();
        out.into_iter().collect()
    }

    /// A source connected and subscribed `products`.
    pub fn connected(&mut self, key: SourceKey, products: &[String]) -> Vec<GuardAction> {
        self.first_live_buckets.entry(key).or_default().clear();
        self.requested
            .insert(key, products.iter().cloned().collect());
        self.confirmed.insert(key, HashSet::new());
        let mut actions = Vec::new();
        let newly: Vec<String> = self
            .without_confirmation(products.iter())
            .into_iter()
            .filter(|p| !self.observed_products.contains(p))
            .collect();
        if !newly.is_empty() {
            let planned_restart = !newly
                .iter()
                .any(|p| self.ever_observed_products.contains(p));
            self.observed_products.extend(newly.iter().cloned());
            self.ever_observed_products.extend(newly.iter().cloned());
            let mut products = newly;
            products.sort();
            actions.push(GuardAction::BeginObservation {
                products,
                restart: false,
                planned_restart,
            });
        }
        self.active.insert(key);
        self.source_products
            .insert(key, products.iter().cloned().collect());
        actions
    }

    /// An active alternate source already saw live trades for `product`
    /// before `bucket`, so this source's partial minute is covered.
    fn confirmed_alternate(&self, product: &str, key: SourceKey, bucket: i64) -> bool {
        self.source_products.iter().any(|(candidate, products)| {
            *candidate != key
                && self.active.contains(candidate)
                && products.contains(product)
                && self
                    .first_live_buckets
                    .get(candidate)
                    .and_then(|b| b.get(product))
                    .is_some_and(|first| *first < bucket)
        })
    }

    /// One parsed (and logically expanded) frame. Returns the actions and
    /// whether the source must reconnect (a sequence gap).
    pub fn message(
        &mut self,
        key: SourceKey,
        m: &Parsed,
        received_at: &DateTime<Utc>,
    ) -> (Vec<GuardAction>, bool) {
        let mut actions = Vec::new();
        // quarantine_uncovered_snapshot_buckets
        let observed_bucket = minute(received_at);
        let mut snapshots: std::collections::BTreeMap<i64, BTreeSet<String>> = Default::default();
        for t in m.trades.iter().filter(|t| t.snapshot) {
            let bucket = minute(&t.event_time);
            if bucket != observed_bucket {
                continue;
            }
            let id = (key, t.product_id.clone(), bucket);
            if self.snapshot_quarantine.contains(&id)
                || self.confirmed_alternate(&t.product_id, key, bucket)
            {
                continue;
            }
            self.snapshot_quarantine.insert(id);
            snapshots
                .entry(bucket)
                .or_default()
                .insert(t.product_id.clone());
        }
        for (bucket, products) in snapshots {
            actions.push(GuardAction::QuarantineBuckets {
                buckets: products.into_iter().map(|p| (p, bucket)).collect(),
                restart: false,
            });
        }
        // quarantine_startup_first_live_buckets
        let first_seen = self.first_live_buckets.entry(key).or_default().clone();
        let first_live: HashSet<String> = m
            .trades
            .iter()
            .filter(|t| {
                !t.snapshot
                    && self.startup_first_live_products.contains(&t.product_id)
                    && !first_seen.contains_key(&t.product_id)
            })
            .map(|t| t.product_id.clone())
            .collect();
        let buckets: BTreeSet<(String, i64)> = m
            .trades
            .iter()
            .filter(|t| {
                !t.snapshot
                    && first_live.contains(&t.product_id)
                    && !self.confirmed_alternate(&t.product_id, key, minute(&t.event_time))
            })
            .map(|t| (t.product_id.clone(), minute(&t.event_time)))
            .collect();
        for p in &first_live {
            self.startup_first_live_products.remove(p);
        }
        if !buckets.is_empty() {
            actions.push(GuardAction::QuarantineBuckets {
                buckets: buckets.into_iter().collect(),
                restart: true,
            });
        }
        // record_live_trade_observations
        let first = self.first_live_buckets.entry(key).or_default();
        for t in m.trades.iter().filter(|t| !t.snapshot) {
            first
                .entry(t.product_id.clone())
                .or_insert_with(|| minute(&t.event_time));
        }
        // health.record_message: sequence continuity, then confirmation
        let gaps = self.record_sequence(key, m);
        if !gaps.is_empty() {
            let uncovered = self.without_confirmation(gaps.iter());
            if !uncovered.is_empty() {
                for p in &uncovered {
                    self.observed_products.remove(p);
                }
                actions.push(GuardAction::QuarantineProducts {
                    products: uncovered,
                    reconnect_recovery: false,
                });
            }
            return (actions, true);
        }
        let requested = self.requested.get(&key).cloned().unwrap_or_default();
        let confirmed = self.confirmed.entry(key).or_default();
        if m.channel == "market_trades" {
            let seen = m
                .trades
                .iter()
                .map(|t| &t.product_id)
                .chain(m.tickers.iter().map(|t| &t.product_id))
                .chain(m.statuses.iter().map(|s| &s.product_id));
            confirmed.extend(seen.filter(|p| requested.contains(*p)).cloned());
        }
        if m.channel == "subscriptions"
            && let Some((_, acked)) = m
                .subscriptions
                .iter()
                .rev()
                .find(|(c, _)| c == "market_trades")
        {
            confirmed.extend(acked.iter().filter(|p| requested.contains(*p)).cloned());
        }
        (actions, false)
    }

    /// health._record_sequence: out-of-order frames are ignored; a skip makes
    /// every requested product of the source unconfirmed.
    fn record_sequence(&mut self, key: SourceKey, m: &Parsed) -> Vec<String> {
        let Some(seq) = m.sequence_num else {
            return Vec::new();
        };
        let previous = self.last_sequence.get(&key).copied();
        if previous.is_some_and(|p| seq <= p) {
            self.out_of_order_messages += 1;
            return Vec::new();
        }
        let mut gaps = Vec::new();
        if previous.is_some_and(|p| seq > p + 1) {
            self.sequence_gaps += 1;
            let requested: BTreeSet<String> = self
                .requested
                .get(&key)
                .cloned()
                .unwrap_or_default()
                .into_iter()
                .collect();
            if let Some(c) = self.confirmed.get_mut(&key) {
                c.retain(|p| !requested.contains(p));
            }
            gaps = requested.into_iter().collect();
        }
        self.last_sequence.insert(key, seq);
        gaps
    }

    /// A source disconnected: products it alone confirmed must be recovered.
    pub fn disconnected(&mut self, key: SourceKey) -> Vec<GuardAction> {
        let previously = self.confirmed.remove(&key).unwrap_or_default();
        self.requested.remove(&key);
        self.last_sequence.remove(&key);
        let lost = self.without_confirmation(previously.iter());
        self.active.remove(&key);
        self.source_products.insert(key, HashSet::new());
        self.snapshot_quarantine.retain(|(k, _, _)| *k != key);
        if lost.is_empty() {
            return Vec::new();
        }
        for p in &lost {
            self.observed_products.remove(p);
        }
        vec![GuardAction::QuarantineProducts {
            products: lost,
            reconnect_recovery: true,
        }]
    }
}
