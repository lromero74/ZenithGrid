//! utils/candle_utils.py TIMEFRAME_MAP / SYNTHETIC_TIMEFRAMES.

pub const TIMEFRAMES: [(&str, i64); 16] = [
    ("ONE_MINUTE", 60),
    ("THREE_MINUTE", 180),
    ("FIVE_MINUTE", 300),
    ("TEN_MINUTE", 600),
    ("FIFTEEN_MINUTE", 900),
    ("THIRTY_MINUTE", 1800),
    ("ONE_HOUR", 3600),
    ("TWO_HOUR", 7200),
    ("FOUR_HOUR", 14400),
    ("SIX_HOUR", 21600),
    ("ONE_DAY", 86400),
    ("TWO_DAY", 172800),
    ("THREE_DAY", 259200),
    ("ONE_WEEK", 604800),
    ("TWO_WEEK", 1209600),
    ("ONE_MONTH", 2592000),
];

/// Synthetic timeframe -> (base timeframe, aggregation factor).
pub const SYNTHETIC: [(&str, &str, i64); 8] = [
    ("THREE_MINUTE", "ONE_MINUTE", 3),
    ("TEN_MINUTE", "FIVE_MINUTE", 2),
    ("FOUR_HOUR", "ONE_HOUR", 4),
    ("TWO_DAY", "ONE_DAY", 2),
    ("THREE_DAY", "ONE_DAY", 3),
    ("ONE_WEEK", "ONE_DAY", 7),
    ("TWO_WEEK", "ONE_DAY", 14),
    ("ONE_MONTH", "ONE_DAY", 30),
];

pub fn seconds(tf: &str) -> Option<i64> {
    TIMEFRAMES.iter().find(|(n, _)| *n == tf).map(|(_, s)| *s)
}

pub fn is_synthetic(tf: &str) -> bool {
    SYNTHETIC.iter().any(|(n, _, _)| *n == tf)
}
