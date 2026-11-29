//! Port of the read-only routes in `app/routers/seasonality_router.py`:
//! `GET /api/seasonality` and `GET /api/seasonality/check-bot`.
//!
//! Mirroring notes (checked against the Python source):
//! - The season math is a pure port of `season_detector.determine_season` /
//!   `get_seasonality_mode` / `seasonality_service.build_seasonality_response`:
//!   halving-cycle season first (never retrograde), Fear & Greed / CoinGecko
//!   ATH / BTC dominance only adjust confidence and signals. The three live
//!   fetches become the Rust metric caches this backend already keeps
//!   (`Metric::FearGreed`, `Metric::Ath`, `Metric::BtcDominance` in
//!   `news_metrics`, fed by the same upstreams), resolved through
//!   `news_metrics::resolve` so a fresh cache wins, a fetch failure falls back
//!   to the stale file, and a missing cache degrades to the same defaults
//!   Python uses when its fetchers fail (`fg=50`, no ATH data, `dom=50`).
//! - The ATH view recomputes `drawdown_pct` / `recovery_pct` from the cached
//!   `current_price` / `ath` with Python's own formulas (`(ath-current)/ath`
//!   positive, `current/ath`), and takes `days_since_ath` from the cache (it
//!   was computed from the full ISO timestamp at fetch time); the cache's
//!   rounded negative `drawdown_pct` is NOT reused.
//! - `timedelta.days` floors toward negative infinity; the Rust day count uses
//!   `div_euclid`, so pre-halving (negative) days match Python exactly.
//! - Signal interpolation uses `{x:.0}` like the rest of the backend
//!   (see `pyfmt`); confidence/progress stay JSON numbers from identical
//!   IEEE754 op order, so bits match Python.
//! - No metric snapshots are recorded: Python's routes write nothing to the
//!   database, so unlike the `/api/news/*` metric endpoints this port
//!   deliberately skips `spawn_snapshots`.
//! - `POST /api/seasonality` (writes settings, disables/enables bots) stays
//!   Python-side, as do the scheduler job and bot-lifecycle gates.
//! - Auth is the `CurrentUser` extractor, i.e. `get_current_user` (no
//!   permission check on either GET, exactly like Python).

use std::collections::HashMap;

use axum::Json;
use axum::Router;
use axum::extract::{RawQuery, State};
use axum::routing::get;
use chrono::{DateTime, TimeZone, Utc};
use serde_json::{Value as JsonValue, json};

use crate::AppState;
use crate::auth::CurrentUser;
use crate::error::ApiResult;
use crate::news_metrics::{self, Clock, Metric};
use crate::params::Params;

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/seasonality", get(get_seasonality))
        .route("/api/seasonality/check-bot", get(check_bot_allowed))
}

// ---------------------------------------------------------------------------
// Season math (pure port of season_detector.py)
// ---------------------------------------------------------------------------

/// Bitcoin halving dates (UTC midnights), oldest first.
fn halving_dates() -> [DateTime<Utc>; 5] {
    let d = |y: i32, m: u32, day: u32| Utc.with_ymd_and_hms(y, m, day, 0, 0, 0).unwrap();
    [
        d(2012, 11, 28),
        d(2016, 7, 9),
        d(2020, 5, 11),
        d(2024, 4, 20),
        d(2028, 4, 17),
    ]
}

/// `(datetime.now(utc) - last_halving).days`: floored, like `timedelta.days`.
fn days_since_halving(now: DateTime<Utc>) -> i64 {
    let mut last = halving_dates()[0];
    for h in halving_dates() {
        if h <= now {
            last = h;
        } else {
            break;
        }
    }
    (now.timestamp() - last.timestamp()).div_euclid(86_400)
}

/// Season boundaries in days from the halving (CYCLE_TIMING in Python).
const SPRING_START: i64 = -180;
const SUMMER_START: i64 = 0;
const FALL_START: i64 = 400;
const WINTER_START: i64 = 550;
const CYCLE_LENGTH: i64 = 1260;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Season {
    Accumulation,
    Bull,
    Distribution,
    Bear,
}

impl Season {
    fn as_str(self) -> &'static str {
        match self {
            Season::Accumulation => "accumulation",
            Season::Bull => "bull",
            Season::Distribution => "distribution",
            Season::Bear => "bear",
        }
    }

    fn meta(self) -> (&'static str, &'static str, &'static str) {
        match self {
            Season::Accumulation => (
                "Spring",
                "Accumulation Phase",
                "Smart money quietly buying. Fear dominates headlines.",
            ),
            Season::Bull => (
                "Summer",
                "Bull Market",
                "Prices rising, optimism growing. Momentum building.",
            ),
            Season::Distribution => (
                "Fall",
                "Distribution Phase",
                "Peak euphoria. Smart money taking profits.",
            ),
            Season::Bear => (
                "Winter",
                "Bear Market",
                "Prices falling, fear spreading. Patience required.",
            ),
        }
    }
}

/// `get_cycle_season_from_halving`: (season, progress, cycle_position).
fn cycle_season_from_halving(days: i64) -> (Season, f64, String) {
    if days < SPRING_START {
        (Season::Bear, 50.0, "Late previous cycle".to_string())
    } else if days < SUMMER_START {
        let len = (SUMMER_START - SPRING_START) as f64;
        let progress = ((days - SPRING_START) as f64 / len) * 100.0;
        (
            Season::Accumulation,
            progress,
            format!("{} days to halving", -days),
        )
    } else if days < FALL_START {
        let len = (FALL_START - SUMMER_START) as f64;
        let progress = ((days - SUMMER_START) as f64 / len) * 100.0;
        (Season::Bull, progress, format!("{days} days post-halving"))
    } else if days < WINTER_START {
        let len = (WINTER_START - FALL_START) as f64;
        let progress = ((days - FALL_START) as f64 / len) * 100.0;
        (
            Season::Distribution,
            progress,
            format!("{days} days post-halving (distribution)"),
        )
    } else {
        let winter_end = CYCLE_LENGTH + SPRING_START;
        let len = (winter_end - WINTER_START) as f64;
        let progress = (((days - WINTER_START) as f64 / len) * 100.0).min(100.0);
        (
            Season::Bear,
            progress,
            format!("{days} days post-halving (bear market)"),
        )
    }
}

/// ATH view for confidence: `(current_price, ath, days_since_ath)`.
type AthView = (f64, f64, i64);

/// `calculate_confidence`: (confidence, signals) without the cycle position.
fn calculate_confidence(
    season: Season,
    fear_greed: Option<i64>,
    ath: Option<AthView>,
    btc_dominance: Option<f64>,
) -> (f64, Vec<String>) {
    let mut signals = Vec::new();
    let mut agreements: i64 = 0;
    let total_checks: i64 = 4;

    let fg = fear_greed.unwrap_or(50);
    let (drawdown, recovery, days_since_ath) = match ath {
        Some((current, high, days)) if high > 0.0 && current > 0.0 => (
            ((high - current) / high) * 100.0,
            (current / high) * 100.0,
            days,
        ),
        _ => (0.0, 100.0, 0),
    };
    let dom = btc_dominance.unwrap_or(50.0);

    match season {
        Season::Accumulation => {
            if fg <= 40 {
                agreements += 1;
                signals.push(format!("Fear & Greed at {fg} (fear zone)"));
            }
            if drawdown >= 30.0 {
                agreements += 1;
                signals.push(format!("Drawdown {drawdown:.0}% from ATH"));
            }
            if dom >= 50.0 {
                agreements += 1;
                signals.push(format!("BTC dominance {dom:.0}%"));
            }
            if days_since_ath >= 300 {
                agreements += 1;
                signals.push(format!("{days_since_ath} days since ATH"));
            }
        }
        Season::Bull => {
            if fg >= 40 {
                agreements += 1;
                signals.push(format!("Fear & Greed at {fg} (optimism)"));
            }
            if recovery >= 50.0 {
                agreements += 1;
                signals.push(format!("Recovery {recovery:.0}% of ATH"));
            }
            if (40.0..=60.0).contains(&dom) {
                agreements += 1;
                signals.push(format!("BTC dominance {dom:.0}% (balanced)"));
            }
            if drawdown <= 40.0 {
                agreements += 1;
                signals.push(format!("Drawdown only {drawdown:.0}%"));
            }
        }
        Season::Distribution => {
            if fg >= 60 {
                agreements += 1;
                signals.push(format!("Fear & Greed at {fg} (greed)"));
            }
            if recovery >= 85.0 {
                agreements += 1;
                signals.push(format!("Near ATH ({recovery:.0}%)"));
            }
            if dom <= 50.0 {
                agreements += 1;
                signals.push(format!("Low BTC dominance {dom:.0}%"));
            }
            if days_since_ath <= 60 {
                agreements += 1;
                signals.push(format!("Recent ATH ({days_since_ath} days ago)"));
            }
        }
        Season::Bear => {
            if fg <= 35 {
                agreements += 1;
                signals.push(format!("Fear & Greed at {fg} (fear)"));
            }
            if drawdown >= 40.0 {
                agreements += 1;
                signals.push(format!("Drawdown {drawdown:.0}% from ATH"));
            }
            if dom >= 55.0 {
                agreements += 1;
                signals.push(format!("Rising BTC dominance {dom:.0}%"));
            }
            if days_since_ath >= 60 {
                agreements += 1;
                signals.push(format!("{days_since_ath} days since ATH"));
            }
        }
    }

    let confidence = 40.0 + (agreements as f64 / total_checks as f64) * 60.0;
    (confidence, signals)
}

struct SeasonStatus {
    season: Season,
    name: String,
    subtitle: String,
    description: String,
    progress: f64,
    confidence: f64,
    signals: Vec<String>,
    halving_days: i64,
    cycle_position: String,
    mode: String,
    btc_allowed: bool,
    usd_allowed: bool,
    threshold_crossed: bool,
}

/// `determine_season` + `get_seasonality_mode` + allowed flags.
fn determine_status(
    now: DateTime<Utc>,
    fear_greed: Option<i64>,
    ath: Option<AthView>,
    btc_dominance: Option<f64>,
) -> SeasonStatus {
    let days = days_since_halving(now);
    let (season, progress, cycle_position) = cycle_season_from_halving(days);
    let (confidence, mut signals) = calculate_confidence(season, fear_greed, ath, btc_dominance);
    signals.insert(0, cycle_position.clone());
    signals.truncate(4);
    let (name, subtitle, description) = season.meta();

    let (mode, threshold_crossed) = match season {
        Season::Bull => {
            if progress >= 80.0 {
                ("risk_off", true)
            } else {
                ("risk_on", false)
            }
        }
        Season::Distribution => ("risk_off", true),
        Season::Bear => {
            if progress >= 80.0 {
                ("risk_on", true)
            } else {
                ("risk_off", false)
            }
        }
        Season::Accumulation => ("risk_on", true),
    };

    SeasonStatus {
        season,
        name: name.to_string(),
        subtitle: subtitle.to_string(),
        description: description.to_string(),
        progress,
        confidence,
        signals,
        halving_days: days,
        cycle_position,
        mode: mode.to_string(),
        btc_allowed: mode == "risk_on",
        usd_allowed: mode == "risk_off",
        threshold_crossed,
    }
}

// ---------------------------------------------------------------------------
// Cache + settings reads
// ---------------------------------------------------------------------------

/// `int(value)` like Python: truncates floats, parses digit strings,
/// anything else is missing (Python raises, the fetcher returns None).
fn py_int_value(v: &JsonValue) -> Option<i64> {
    if let Some(i) = v.as_i64() {
        return Some(i);
    }
    if let Some(f) = v.as_f64() {
        return Some(f.trunc() as i64);
    }
    if let Some(s) = v.as_str() {
        return s.parse::<i64>().ok();
    }
    None
}

fn fear_greed_value(cache: &JsonValue) -> Option<i64> {
    let data = cache.get("data")?;
    py_int_value(data.get("value")?)
}

fn ath_view(cache: &JsonValue) -> Option<AthView> {
    let current = cache.get("current_price")?.as_f64()?;
    let high = cache.get("ath")?.as_f64()?;
    if high <= 0.0 || current <= 0.0 {
        return None;
    }
    let days = cache.get("days_since_ath")?.as_i64().unwrap_or(0);
    Some((current, high, days))
}

fn btc_dominance_value(cache: &JsonValue) -> Option<f64> {
    cache.get("btc_dominance")?.as_f64()
}

async fn settings_map(state: &AppState, keys: &[&str]) -> ApiResult<HashMap<String, String>> {
    let rows: Vec<(String, Option<String>)> =
        sqlx::query_as("SELECT key, value FROM system.settings WHERE key = ANY($1)")
            .bind(keys)
            .fetch_all(&state.db)
            .await
            .map_err(crate::error::ApiError::from)?;
    let mut map = HashMap::new();
    for (k, v) in rows {
        if let Some(v) = v {
            map.insert(k, v);
        }
    }
    Ok(map)
}

struct Inputs {
    fear_greed: Option<i64>,
    ath: Option<AthView>,
    btc_dominance: Option<f64>,
}

/// Resolve the three metric caches concurrently (Python gathers the three
/// live fetches); a missing/unresolvable cache degrades to Python's
/// fetcher-failure defaults downstream.
async fn read_inputs() -> Inputs {
    let dir = super::news::repo_root();
    let clock = Clock::system();
    let (fg, ath, dom) = tokio::join!(
        news_metrics::resolve(news_metrics::shared_http(), &dir, clock, Metric::FearGreed),
        news_metrics::resolve(news_metrics::shared_http(), &dir, clock, Metric::Ath),
        news_metrics::resolve(
            news_metrics::shared_http(),
            &dir,
            clock,
            Metric::BtcDominance
        ),
    );
    Inputs {
        fear_greed: fg.value.as_ref().and_then(fear_greed_value),
        ath: ath.value.as_ref().and_then(ath_view),
        btc_dominance: dom.value.as_ref().and_then(btc_dominance_value),
    }
}

// ---------------------------------------------------------------------------
// Handlers
// ---------------------------------------------------------------------------

/// `GET /api/seasonality`: current status; `btc/usd_bots_allowed` are forced
/// true while the feature is disabled, exactly like Python.
async fn get_seasonality(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<JsonValue>> {
    let _ = user;
    let settings = settings_map(
        &state,
        &["seasonality_enabled", "seasonality_last_transition"],
    )
    .await?;
    let enabled = settings
        .get("seasonality_enabled")
        .is_some_and(|v| v == "true");
    let last_transition = settings.get("seasonality_last_transition").cloned();
    let inputs = read_inputs().await;
    let s = determine_status(
        Utc::now(),
        inputs.fear_greed,
        inputs.ath,
        inputs.btc_dominance,
    );
    Ok(Json(json!({
        "enabled": enabled,
        "season": s.season.as_str(),
        "season_name": s.name,
        "subtitle": s.subtitle,
        "description": s.description,
        "progress": s.progress,
        "confidence": s.confidence,
        "signals": s.signals,
        "mode": s.mode,
        "btc_bots_allowed": s.btc_allowed || !enabled,
        "usd_bots_allowed": s.usd_allowed || !enabled,
        "threshold_crossed": s.threshold_crossed,
        "last_transition": last_transition,
        "halving_days": s.halving_days,
        "cycle_position": s.cycle_position,
    })))
}

/// `GET /api/seasonality/check-bot?bot_type=...`: allow/deny with reason.
/// `bot_type` goes through the shared query helpers (not axum's `Query`
/// extractor) so a missing param is FastAPI's 422 `missing` shape, not
/// axum's plain-text 400 — verified identical against the Python app.
async fn check_bot_allowed(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<JsonValue>> {
    let _ = user;
    let mut p = Params::new(query.as_deref());
    let bot_type = p.query_req_str("bot_type", 0, usize::MAX);
    p.finish()?;
    let bot_type = bot_type.expect("validated");
    let settings = settings_map(&state, &["seasonality_enabled"]).await?;
    let enabled = settings
        .get("seasonality_enabled")
        .is_some_and(|v| v == "true");
    if !enabled {
        return Ok(Json(json!({"allowed": true, "reason": null})));
    }
    let inputs = read_inputs().await;
    let s = determine_status(
        Utc::now(),
        inputs.fear_greed,
        inputs.ath,
        inputs.btc_dominance,
    );
    let lowered = bot_type.to_lowercase();
    let season_str = format!("{} at {:.0}%", s.name, s.progress);
    let mode_str = s.mode.replace('_', "-");
    if lowered == "btc" {
        if s.btc_allowed {
            return Ok(Json(json!({"allowed": true, "reason": null})));
        }
        return Ok(Json(json!({
            "allowed": false,
            "reason": format!("BTC bots are blocked during {mode_str} mode ({season_str})"),
        })));
    }
    if lowered == "usd" {
        if s.usd_allowed {
            return Ok(Json(json!({"allowed": true, "reason": null})));
        }
        return Ok(Json(json!({
            "allowed": false,
            "reason": format!("USD bots are blocked during {mode_str} mode ({season_str})"),
        })));
    }
    Ok(Json(json!({"allowed": true, "reason": null})))
}

// ---------------------------------------------------------------------------
// Unit tests (pure math; live HTTP parity lives in parity/test_seasonality_ro.py)
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    fn utc(y: i32, m: u32, d: u32) -> DateTime<Utc> {
        Utc.with_ymd_and_hms(y, m, d, 12, 0, 0).unwrap()
    }

    #[test]
    fn halving_day_count_matches_python() {
        // 2024-04-20 is a halving day: day 0, Summer at 0%.
        assert_eq!(days_since_halving(utc(2024, 4, 20)), 0);
        assert_eq!(days_since_halving(utc(2024, 4, 21)), 1);
        // The loop keeps the latest PAST halving, so days is >= 0 after
        // 2012: 2028-01-18 counts from the 2024 halving (verified: 1368).
        // div_euclid still floors like timedelta.days on the way.
        assert_eq!(days_since_halving(utc(2028, 1, 18)), 1368);
        // Far future picks the latest past halving (2028-04-17).
        assert_eq!(days_since_halving(utc(2028, 4, 17)), 0);
    }

    #[test]
    fn season_boundaries_match_python() {
        let (s, p, c) = cycle_season_from_halving(-200);
        assert_eq!(
            (s, p, c),
            (Season::Bear, 50.0, "Late previous cycle".to_string())
        );
        let (s, p, c) = cycle_season_from_halving(-100);
        assert_eq!(s, Season::Accumulation);
        assert!((p - (80.0 / 180.0) * 100.0).abs() < 1e-12);
        assert_eq!(c, "100 days to halving");
        let (s, p, c) = cycle_season_from_halving(100);
        assert_eq!(s, Season::Bull);
        assert!((p - 25.0).abs() < 1e-12);
        assert_eq!(c, "100 days post-halving");
        let (s, p, c) = cycle_season_from_halving(450);
        assert_eq!(s, Season::Distribution);
        assert!((p - (50.0 / 150.0) * 100.0).abs() < 1e-12);
        assert_eq!(c, "450 days post-halving (distribution)");
        let (s, p, c) = cycle_season_from_halving(700);
        assert_eq!(s, Season::Bear);
        assert!((p - (150.0 / 530.0) * 100.0).abs() < 1e-12);
        assert_eq!(c, "700 days post-halving (bear market)");
        // Winter caps at 100.
        let (_, p, _) = cycle_season_from_halving(5000);
        assert_eq!(p, 100.0);
    }

    #[test]
    fn mode_thresholds_match_python() {
        // Bull before 80%: risk_on; at 80%: risk_off + crossed.
        let early = determine_status(utc(2024, 8, 8), None, None, None);
        assert_eq!(early.season, Season::Bull);
        assert_eq!(
            (early.mode.as_str(), early.threshold_crossed),
            ("risk_on", false)
        );
        // Day 320 of the cycle is exactly 80% through Summer.
        let late = determine_status(utc(2025, 3, 6), None, None, None);
        assert_eq!(
            (late.mode.as_str(), late.threshold_crossed),
            ("risk_off", true)
        );
        // Fall is all risk_off; Winter flips at 80%.
        let fall = determine_status(utc(2025, 9, 1), None, None, None);
        assert_eq!(
            (fall.mode.as_str(), fall.threshold_crossed),
            ("risk_off", true)
        );
        // Pre-halving dates still count from the last PAST halving (verified
        // against Python): 2024-02-10 is Winter at capped 100% -> risk_on.
        let pre = determine_status(utc(2024, 2, 10), None, None, None);
        assert_eq!(pre.season, Season::Bear);
        assert_eq!(pre.progress, 100.0);
        assert_eq!(
            (pre.mode.as_str(), pre.threshold_crossed),
            ("risk_on", true)
        );
        let winter_early = determine_status(utc(2026, 2, 1), None, None, None);
        assert_eq!(
            (winter_early.mode.as_str(), winter_early.threshold_crossed),
            ("risk_off", false)
        );
    }

    #[test]
    fn confidence_defaults_match_python_without_indicators() {
        // No indicators: fg=50, drawdown=0, recovery=100, days=0, dom=50.
        // Summer/bull day 100: fg>=40, recovery>=50, dom in 40..60,
        // drawdown<=40 -> 4/4 -> 100.0.
        let s = determine_status(utc(2024, 7, 29), None, None, None);
        assert_eq!(s.confidence, 100.0);
        assert_eq!(s.signals.len(), 4);
        assert_eq!(s.signals[0], "100 days post-halving");
        assert!(s.signals[1..].contains(&"Fear & Greed at 50 (optimism)".to_string()));
    }

    #[test]
    fn confidence_scoring_matches_python_with_indicators() {
        // Winter/bear with fear, deep drawdown, high dominance, old ATH:
        // 4/4 -> 100.0; signals capped at 4 with cycle position first.
        let s = determine_status(
            utc(2026, 2, 1),
            Some(20),
            Some((50_000.0, 100_000.0, 400)),
            Some(60.0),
        );
        assert_eq!(s.confidence, 100.0);
        assert_eq!(s.signals.len(), 4);
        assert_eq!(
            s.signals,
            vec![
                "652 days post-halving (bear market)".to_string(),
                "Fear & Greed at 20 (fear)".to_string(),
                "Drawdown 50% from ATH".to_string(),
                "Rising BTC dominance 60%".to_string(),
            ]
        );
    }

    #[test]
    fn allowed_flags_follow_mode() {
        let on = determine_status(utc(2024, 7, 29), None, None, None);
        assert_eq!((on.btc_allowed, on.usd_allowed), (true, false));
        let off = determine_status(utc(2025, 9, 1), None, None, None);
        assert_eq!((off.btc_allowed, off.usd_allowed), (false, true));
    }
}
