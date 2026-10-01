//! Port of market_stream/rollups.rollup_closed_candles with the shared
//! utils/candle_utils fill_candle_gaps + aggregate_candles semantics.

use rust_decimal::Decimal;

use super::models::ClosedCandle;
use super::timeframes::{is_synthetic, seconds};

/// The dict shape Python passes between fill and aggregate.
#[derive(Clone, Debug)]
struct Row {
    start: i64,
    open: Decimal,
    high: Decimal,
    low: Decimal,
    close: Decimal,
    volume: Decimal,
    trade_count: i64,
    synthetic: bool,
    synthetic_count: i64,
    synthetic_total: i64,
}

fn fill(start: i64, price: Decimal) -> Row {
    Row {
        start,
        open: price,
        high: price,
        low: price,
        close: price,
        volume: Decimal::ZERO,
        trade_count: 0,
        synthetic: true,
        synthetic_count: 0,
        synthetic_total: 0,
    }
}

fn validate_prior_close(p: Option<Decimal>) -> Result<Decimal, String> {
    match p {
        Some(v) if v > Decimal::ZERO => Ok(v),
        _ => Err("authoritative candle prior close must be finite and positive".into()),
    }
}

/// fill_candle_gaps
fn fill_candle_gaps(
    candles: Vec<Row>,
    interval: i64,
    max_candles: usize,
    window: Option<(i64, i64)>,
    prior_close: Option<Decimal>,
) -> Result<Vec<Row>, String> {
    let mut source = candles;
    if let Some((ws, we)) = window {
        if ws < 0 || we <= ws || ws % interval != 0 || we % interval != 0 {
            return Err("authoritative candle window bounds must be aligned".into());
        }
        let span = ((we - ws) / interval) as usize;
        if span > max_candles {
            return Err("authoritative candle window exceeds max_candles".into());
        }
        if source.is_empty() {
            if prior_close.is_none() {
                return Ok(Vec::new());
            }
            let p = validate_prior_close(prior_close)?;
            return Ok((ws..we)
                .step_by(interval as usize)
                .map(|s| fill(s, p))
                .collect());
        }
        source.retain(|c| ws <= c.start && c.start < we);
        if source.is_empty() {
            return Ok(Vec::new());
        }
        if source[0].start > ws {
            let Some(p) = prior_close else {
                return Err("authoritative leading candle fill requires a prior close".into());
            };
            validate_prior_close(Some(p))?;
            source.insert(0, fill(ws, p));
        }
        let final_start = we - interval;
        let last = source[source.len() - 1].clone();
        if last.start < final_start {
            source.push(fill(final_start, last.close));
        }
    } else if source.len() < 2 {
        return Ok(source);
    }
    let mut filled: Vec<Row> = Vec::with_capacity(source.len());
    for (i, candle) in source.into_iter().enumerate() {
        if i > 0 {
            let prev = filled[filled.len() - 1].clone();
            let missing = (candle.start - prev.start) / interval - 1;
            for j in 1..=missing.max(0) {
                filled.push(fill(prev.start + j * interval, prev.close));
                if filled.len() >= max_candles {
                    break;
                }
            }
        }
        filled.push(candle);
        if filled.len() >= max_candles {
            break;
        }
    }
    if filled.len() > max_candles {
        let cut = filled.len() - max_candles;
        filled.drain(..cut);
    }
    Ok(filled)
}

/// aggregate_candles(..., base_interval_seconds=interval, include_partial=False, use_decimal=True)
fn aggregate(rows: Vec<Row>, factor: i64, interval: i64) -> Vec<Row> {
    let target = interval * factor;
    let mut rows = rows;
    rows.sort_by_key(|r| r.start); // stable, like Python's sorted
    let mut groups: Vec<(i64, Vec<Row>)> = Vec::new();
    for r in rows {
        let bucket = r.start.div_euclid(target) * target;
        match groups.iter_mut().find(|(b, _)| *b == bucket) {
            Some((_, g)) => g.push(r),
            None => groups.push((bucket, vec![r])),
        }
    }
    let mut out = Vec::new();
    for (aligned, group) in groups {
        let mut starts: Vec<i64> = group.iter().map(|r| r.start).collect();
        starts.sort_unstable();
        starts.dedup();
        let expected: Vec<i64> = (0..factor).map(|i| aligned + i * interval).collect();
        if group.len() as i64 != factor || starts != expected {
            continue; // include_partial=False
        }
        let (mut high, mut low, mut volume) = (group[0].high, group[0].low, Decimal::ZERO);
        let mut trades = 0;
        let mut synth = 0;
        for r in &group {
            if r.high > high {
                high = r.high;
            }
            if r.low < low {
                low = r.low;
            }
            volume += r.volume;
            trades += r.trade_count;
            synth += i64::from(r.synthetic);
        }
        out.push(Row {
            start: aligned,
            open: group[0].open,
            high,
            low,
            close: group[group.len() - 1].close,
            volume,
            trade_count: trades,
            synthetic: synth > 0 && synth == group.len() as i64,
            synthetic_count: if synth > 0 { synth } else { 0 },
            synthetic_total: if synth > 0 { group.len() as i64 } else { 0 },
        });
    }
    out
}

#[allow(clippy::too_many_arguments)]
pub fn rollup_closed_candles(
    candles: &[ClosedCandle],
    timeframe: &str,
    source_start: Option<i64>,
    source_end: Option<i64>,
    prior_close: Option<Decimal>,
    product_id: Option<&str>,
    source_timeframe: Option<&str>,
) -> Result<Vec<ClosedCandle>, String> {
    let target =
        seconds(timeframe).ok_or_else(|| format!("unsupported candle timeframe: {timeframe}"))?;
    let (resolved_product, resolved_source): (String, String) = if let Some(first) = candles.first()
    {
        if candles.iter().any(|c| c.product_id != first.product_id) {
            return Err("rollup candles must belong to one product".into());
        }
        if candles.iter().any(|c| c.timeframe != first.timeframe) {
            return Err("rollup candles must use one source timeframe".into());
        }
        if product_id.is_some_and(|p| p != first.product_id) {
            return Err("rollup product identity does not match source candles".into());
        }
        if source_timeframe.is_some_and(|t| t != first.timeframe) {
            return Err("rollup source timeframe does not match source candles".into());
        }
        (first.product_id.clone(), first.timeframe.clone())
    } else {
        if source_start.is_none() || source_end.is_none() || prior_close.is_none() {
            return Ok(Vec::new());
        }
        if product_id.is_none() && source_timeframe.is_none() {
            return Ok(Vec::new());
        }
        match (product_id.filter(|p| !p.is_empty()), source_timeframe) {
            (Some(p), Some(t)) => (p.to_string(), t.to_string()),
            _ => return Err("quiet rollup requires product and source timeframe identity".into()),
        }
    };
    let src_interval = seconds(&resolved_source)
        .ok_or_else(|| format!("unsupported source candle timeframe: {resolved_source}"))?;
    if timeframe == resolved_source && source_start.is_none() {
        return Ok(candles.to_vec());
    }
    if timeframe != resolved_source && (target <= src_interval || target % src_interval != 0) {
        return Err("rollup target must be a larger multiple of the source timeframe".into());
    }
    let factor = target / src_interval;
    let window = match (source_start, source_end) {
        (None, None) => None,
        (Some(s), Some(e)) => {
            if s < 0 || e <= s || s % target != 0 || e % target != 0 {
                return Err(
                    "rollup source bounds must contain complete UTC-aligned target windows".into(),
                );
            }
            Some((s, e))
        }
        _ => return Err("rollup source bounds must be provided together".into()),
    };
    let mut rows: Vec<Row> = candles
        .iter()
        .map(|c| Row {
            start: c.start,
            open: c.open,
            high: c.high,
            low: c.low,
            close: c.close,
            volume: c.volume,
            trade_count: c.trade_count,
            synthetic: c.synthetic,
            synthetic_count: c.synthetic_count,
            synthetic_total: c.synthetic_total,
        })
        .collect();
    rows.sort_by_key(|r| r.start);
    if let Some((s, e)) = window
        && !rows.is_empty()
        && (rows[0].start < s || rows[rows.len() - 1].start >= e)
    {
        return Err("rollup candles must stay within the authoritative source bounds".into());
    }
    let span = match window {
        Some((s, e)) => ((e - s) / src_interval) as usize,
        None => ((rows[rows.len() - 1].start - rows[0].start) / src_interval + 1) as usize,
    };
    let max_candles = rows.len().max(span);
    let filled = fill_candle_gaps(rows, src_interval, max_candles, window, prior_close)?;
    if filled.is_empty() {
        return Ok(Vec::new());
    }
    let mut aggregated = if factor == 1 {
        filled
    } else {
        aggregate(filled, factor, src_interval)
    };
    if factor > 1 && !is_synthetic(timeframe) {
        for r in &mut aggregated {
            r.synthetic_count = 0;
            r.synthetic_total = 0;
        }
    }
    Ok(aggregated
        .into_iter()
        .map(|r| ClosedCandle {
            product_id: resolved_product.clone(),
            timeframe: timeframe.to_string(),
            start: r.start,
            open: r.open,
            high: r.high,
            low: r.low,
            close: r.close,
            volume: r.volume,
            trade_count: r.trade_count,
            synthetic: r.synthetic,
            synthetic_count: r.synthetic_count,
            synthetic_total: r.synthetic_total,
        })
        .collect())
}
