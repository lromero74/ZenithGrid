//! Port of market_data_router._fetch_native_candles_paged for the future chart route.
//! Only native intervals. Public reads must pass the shared permit and cooldown hooks.
use super::{BoundedCandleBackfill, FetchError, MAX_CANDLES_PER_REQUEST, convert_rest_candle};
use crate::stream::models::{ClosedCandle, is_native_timeframe, is_valid_product_id};
use crate::stream::timeframes::seconds;
use std::collections::BTreeMap;

impl BoundedCandleBackfill {
    /// Walk backwards across sparse pages without expanding the original request budget.
    /// Returns oldest first, before chart gap filling. Never publishes to the trading store.
    pub async fn fetch_native_candles_paged(
        &self,
        product: &str,
        interval: &str,
        mut end: i64,
        limit: usize,
    ) -> Result<Vec<ClosedCandle>, FetchError> {
        if !is_valid_product_id(product)
            || !is_native_timeframe(interval)
            || !(1..=1000).contains(&limit)
        {
            return Err(FetchError::Failed("invalid chart history request".into()));
        }
        let step =
            seconds(interval).ok_or_else(|| FetchError::Failed("unknown interval".into()))?;
        let page_size = MAX_CANDLES_PER_REQUEST as usize;
        let pages = limit.div_ceil(page_size) as i64;
        if self.permit.is_none()
            || self.rate_limit_observer.is_none()
            || pages > self.max_requests_per_run
            || self.max_requests_per_batch.is_some_and(|cap| pages > cap)
        {
            return Err(FetchError::Failed(
                "chart history requires sufficient coordinated REST budget".into(),
            ));
        }

        let mut rows = BTreeMap::new();
        for _ in 0..pages {
            let count = page_size.min(limit - rows.len()) as i64;
            if end < step * count {
                return Err(FetchError::Failed("invalid chart history window".into()));
            }
            let start = end - step * count;
            let page = self
                .fetch_window((product.into(), start, end, interval.into()))
                .await?;
            // Empty windows consume one permit and advance past the entire hole.
            let mut oldest = if page.is_empty() { start } else { end };
            for raw in page {
                let candle =
                    convert_rest_candle(product, &raw, interval).map_err(FetchError::Failed)?;
                oldest = oldest.min(candle.start);
                // Newer pages win on boundary overlap.
                rows.entry(candle.start).or_insert(candle);
            }
            if rows.len() >= limit {
                break;
            }
            end = oldest - step;
        }
        let excess = rows.len().saturating_sub(limit);
        Ok(rows.into_values().skip(excess).collect())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::stream::backfill::{Fetcher, Owner};
    use serde_json::json;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::{Arc, Mutex};

    // Same page shapes as TestFetchNativeCandlesPaged in test_market_data_router.py.
    #[tokio::test]
    async fn native_page_budget() {
        for (limit, sizes, expected) in [
            (50, vec![50], 50),
            (700, vec![300, 47, 300], 647),
            (700, vec![300, 0, 100], 400),
            (1000, vec![0, 0, 0, 0], 0),
        ] {
            let calls = Arc::new(Mutex::new(Vec::new()));
            let log = calls.clone();
            let pages = sizes.clone();
            let fetcher: Fetcher = Arc::new(move |(_, start, end, _)| {
                let mut windows = log.lock().unwrap();
                let size = pages[windows.len()];
                windows.push((start, end));
                Box::pin(async move {
                    Ok((1..=size)
                        .map(|i| {
                            json!({
                                "start": (end - i * 300).to_string(), "open": "1", "high": "2",
                                "low": "1", "close": "2", "volume": "0"
                            })
                        })
                        .collect())
                })
            });
            let permits = Arc::new(AtomicUsize::new(0));
            let count = permits.clone();
            let reader = BoundedCandleBackfill::new(fetcher, 1, 4, None, Owner::Repair)
                .unwrap()
                .with_permit(Arc::new(move |_| {
                    count.fetch_add(1, Ordering::SeqCst);
                    Box::pin(async { Ok(()) })
                }))
                .with_rate_limit_observer(Arc::new(|| Box::pin(async {})));
            let rows = reader
                .fetch_native_candles_paged("BTC-USD", "FIVE_MINUTE", 1_700_000_000, limit)
                .await
                .unwrap();
            assert_eq!(rows.len(), expected);
            assert!(rows.windows(2).all(|pair| pair[0].start < pair[1].start));
            assert_eq!(permits.load(Ordering::SeqCst), sizes.len());
            let windows = calls.lock().unwrap();
            assert_eq!(windows.len(), sizes.len());
            assert_eq!(windows[0].1 - windows[0].0, 300 * limit.min(300) as i64);
            if limit == 700 {
                assert_eq!(
                    windows[2].1,
                    1_700_000_000 - 300 * (if sizes[1] == 0 { 602 } else { 349 })
                );
            }
        }
    }

    #[tokio::test]
    async fn native_history_rejects_unbudgeted_reads() {
        let fetcher: Fetcher = Arc::new(|_| panic!("unexpected transport"));
        let reader = BoundedCandleBackfill::new(fetcher, 1, 1, None, Owner::Repair).unwrap();
        assert!(
            reader
                .fetch_native_candles_paged("BTC-USD", "ONE_MINUTE", 100000, 1)
                .await
                .is_err()
        );
        let reader = reader
            .with_permit(Arc::new(|_| panic!("unexpected permit")))
            .with_rate_limit_observer(Arc::new(|| Box::pin(async {})));
        for (symbol, tf, limit) in [
            ("BTC-USD", "ONE_MINUTE", 0),
            ("BTC-USD", "ONE_MINUTE", 301),
            ("BTC-USD", "THREE_MINUTE", 1),
            ("bad", "ONE_DAY", 1),
        ] {
            assert!(
                reader
                    .fetch_native_candles_paged(symbol, tf, 100000, limit)
                    .await
                    .is_err()
            );
        }
    }

    #[tokio::test]
    async fn native_history_stops_on_throttle() {
        let events = Arc::new(AtomicUsize::new(0));
        let counter = events.clone();
        let reader = BoundedCandleBackfill::new(
            Arc::new(|_| Box::pin(async { Err(FetchError::RateLimited) })),
            1,
            4,
            None,
            Owner::Repair,
        )
        .unwrap()
        .with_permit(Arc::new(|_| Box::pin(async { Ok(()) })))
        .with_rate_limit_observer(Arc::new(move || {
            counter.fetch_add(1, Ordering::SeqCst);
            Box::pin(async {})
        }));
        assert_eq!(
            reader
                .fetch_native_candles_paged("BTC-USD", "ONE_MINUTE", 100000, 1000)
                .await,
            Err(FetchError::RateLimited)
        );
        assert_eq!(events.load(Ordering::SeqCst), 1);
    }

    #[tokio::test]
    async fn native_history_overlaps_keep_newest() {
        let fetcher: Fetcher = Arc::new(|(_, _, end, _)| {
            Box::pin(async move {
                let starts = if end == 100000 {
                    [99940, 99880]
                } else {
                    [99880, 99820]
                };
                Ok(starts.into_iter().map(|start| json!({
                "start": start, "open":"1", "high":"1", "low":"1", "close":"1", "volume":end
            })).collect())
            })
        });
        let reader = BoundedCandleBackfill::new(fetcher, 1, 2, None, Owner::Repair)
            .unwrap()
            .with_permit(Arc::new(|_| Box::pin(async { Ok(()) })))
            .with_rate_limit_observer(Arc::new(|| Box::pin(async {})));
        let rows = reader
            .fetch_native_candles_paged("BTC-USD", "ONE_MINUTE", 100000, 301)
            .await
            .unwrap();
        assert_eq!(
            rows.iter().map(|row| row.start).collect::<Vec<_>>(),
            [99820, 99880, 99940]
        );
        assert_eq!(rows[1].volume, 100000.into());
    }
}
