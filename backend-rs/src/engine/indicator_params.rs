//! Parameter objects for the aggregate indicators the strategy snapshot builds:
//! ports of the `@dataclass` params in `app/indicators/`
//! (`ai_spot_opinion.py`, `bull_flag_indicator.py`, `vwap_bounce_indicator.py`,
//! `qfl_indicator.py`, `fear_greed_indicator.py`).
//!
//! Only the parameter objects live here, not the evaluators: the evaluators do
//! network/AI work. Field names and defaults are those of the Python dataclasses,
//! so the serialized form matches `dataclasses.asdict(...)` bit-for-bit for the
//! numeric fields (pinned by `tests/golden_strategy_helpers.rs`).

use serde::Serialize;
use serde_json::{Map, Value};

use super::pyconfig::{PyResult, py_float, py_int};

/// `config.get(key, default)` with a JSON default (present-null is kept).
fn or_default(config: &Map<String, Value>, key: &str, default: Value) -> Value {
    match config.get(key) {
        Some(v) => v.clone(),
        None => default,
    }
}

/// `AISpotOpinionParams` — `build_ai_params` fills four fields and leaves the
/// speculative/prefilter knobs at their dataclass defaults.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct AiSpotOpinionParams {
    pub ai_model: Value,
    pub ai_model_override: Option<String>,
    pub ai_timeframe: Value,
    pub ai_min_confidence: Value,
    pub enable_buy_prefilter: Value,
    pub prefilter_rsi_max: f64,
    pub prefilter_volume_min_ratio: f64,
    pub prefilter_max_drop_24h: f64,
    pub speculative_mode: bool,
    pub target_multiple: f64,
    pub target_horizon_hours: i64,
    pub prefilter_max_gain_24h: Option<f64>,
    pub prefilter_min_gain_24h: Option<f64>,
}

/// `AISpotOpinionParams()` — the dataclass field defaults.
impl Default for AiSpotOpinionParams {
    fn default() -> Self {
        AiSpotOpinionParams {
            ai_model: Value::from("claude"),
            ai_model_override: None,
            ai_timeframe: Value::from("15m"),
            ai_min_confidence: Value::from(60),
            enable_buy_prefilter: Value::Bool(true),
            prefilter_rsi_max: 70.0,
            prefilter_volume_min_ratio: 1.2,
            prefilter_max_drop_24h: 10.0,
            speculative_mode: false,
            target_multiple: 2.0,
            target_horizon_hours: 24,
            prefilter_max_gain_24h: None,
            prefilter_min_gain_24h: None,
        }
    }
}

/// `BullFlagParams` — the two volume knobs are never set by the strategy builder,
/// so they keep their plain dataclass defaults.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct BullFlagParams {
    pub timeframe: Value,
    pub min_pole_candles: Value,
    pub min_pole_gain_pct: Value,
    pub min_pullback_candles: Value,
    pub max_pullback_candles: Value,
    pub pullback_retracement_max: Value,
    pub reward_risk_ratio: Value,
    pub require_volume_spike: bool,
    pub volume_multiplier: f64,
}

impl Default for BullFlagParams {
    fn default() -> Self {
        BullFlagParams {
            timeframe: Value::from("FIFTEEN_MINUTE"),
            min_pole_candles: Value::from(3),
            min_pole_gain_pct: Value::from(3.0),
            min_pullback_candles: Value::from(2),
            max_pullback_candles: Value::from(8),
            pullback_retracement_max: Value::from(50.0),
            reward_risk_ratio: Value::from(2.0),
            require_volume_spike: false,
            volume_multiplier: 5.0,
        }
    }
}

/// `VWAPBounceParams(timeframe=...)` — the aggregate snapshot passes a value
/// taken straight off the condition, so it is kept untyped like Python does.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct VwapBounceParams {
    pub timeframe: Value,
}

impl VwapBounceParams {
    pub fn new(timeframe: Value) -> Self {
        VwapBounceParams { timeframe }
    }
}

/// `QFLParams`.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct QflParams {
    pub base_timeframe: Value,
    pub crack_timeframe: Value,
    pub lookback_candles: i64,
    pub bounce_pct: f64,
    pub crack_pct: f64,
    pub pivot_window: i64,
}

impl QflParams {
    pub const DEFAULT_LOOKBACK_CANDLES: i64 = 100;
    pub const DEFAULT_BOUNCE_PCT: f64 = 3.0;
    pub const DEFAULT_CRACK_PCT: f64 = 2.0;
    pub const DEFAULT_PIVOT_WINDOW: i64 = 3;

    /// Port of `QFLParams.from_config` (the `timeframe` key is the backwards-
    /// compatible crack-detection timeframe).
    pub fn from_config(config: &Map<String, Value>) -> PyResult<Self> {
        let default_tf = or_default(config, "timeframe", Value::from("ONE_HOUR"));
        Ok(QflParams {
            base_timeframe: or_default(config, "qfl_base_timeframe", Value::from("ONE_HOUR")),
            crack_timeframe: or_default(config, "qfl_crack_timeframe", default_tf),
            lookback_candles: py_int(&or_default(
                config,
                "qfl_lookback_candles",
                Value::from(Self::DEFAULT_LOOKBACK_CANDLES),
            ))?,
            bounce_pct: py_float(&or_default(
                config,
                "qfl_bounce_pct",
                Value::from(Self::DEFAULT_BOUNCE_PCT),
            ))?,
            crack_pct: py_float(&or_default(
                config,
                "qfl_crack_pct",
                Value::from(Self::DEFAULT_CRACK_PCT),
            ))?,
            pivot_window: py_int(&or_default(
                config,
                "qfl_pivot_window",
                Value::from(Self::DEFAULT_PIVOT_WINDOW),
            ))?,
        })
    }
}

/// `FearGreedParams` (the cache TTL only; the evaluator itself hits the network).
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct FearGreedParams {
    pub cache_ttl_seconds: i64,
}

impl FearGreedParams {
    pub const DEFAULT_CACHE_TTL_SECONDS: i64 = 3600;

    pub fn from_config(config: &Map<String, Value>) -> PyResult<Self> {
        Ok(FearGreedParams {
            cache_ttl_seconds: py_int(&or_default(
                config,
                "fear_greed_cache_ttl",
                Value::from(Self::DEFAULT_CACHE_TTL_SECONDS),
            ))?,
        })
    }
}
