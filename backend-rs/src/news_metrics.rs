//! Market-metric upstream fetchers: a port of
//! `backend/app/services/market_metrics_service.py` (`fetch_*`), which is
//! authoritative. Each fetcher is a pure function of an injected HTTP
//! transport and clock; it returns the cache JSON Python would have written
//! plus the `metric_snapshots` rows Python would have recorded. The caller
//! (`resolve`) owns cache-file IO, so the Rust handlers refresh the same
//! `*_cache.json` files and `reporting.metric_snapshots` rows as Python.
//!
//! Python behaviours mirrored on purpose (do not "fix" here, see report):
//! - there is no in-flight dedupe/lock in Python, so none here;
//! - `fetch_btc_rsi` builds its window from `int(utcnow().timestamp())`, i.e.
//!   a naive UTC datetime interpreted as LOCAL time;
//! - the Fear & Greed `timestamp` is `datetime.fromtimestamp(...)` (host local);
//! - `/btc-supply` makes a single fetch attempt (no retry) and then 503s.

use std::collections::HashMap;
use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use chrono::{FixedOffset, Local, NaiveDate, NaiveDateTime, TimeZone, Utc};
use serde_json::{Map, Value, json};

use crate::pyfmt::py_round;
use crate::pytime::{isoformat, utcnow};
use crate::routes::news::{fresh_cache_in, parse_cached_at, read_cache_file_in};

/// `ExchangeUnavailableError` stand-in: any upstream failure.
#[derive(Debug, Clone, PartialEq)]
pub struct FetchError(pub String);

type FetchResult<T> = Result<T, FetchError>;

fn bad<T>(msg: &str) -> FetchResult<T> {
    Err(FetchError(msg.to_string()))
}

/// HTTP GET returning `(status, body text)`. The existing exchange
/// `Transport` parses JSON bodies, but `blockchain.info` answers plain text,
/// so the metrics side has its own tiny seam.
#[allow(async_fn_in_trait)]
pub trait MetricsHttp: Send + Sync {
    async fn get(&self, url: &str, timeout_secs: u64) -> Result<(u16, String), String>;
}

/// Production transport (Python's shared aiohttp session, `User-Agent` header).
pub struct ReqwestMetricsHttp {
    client: reqwest::Client,
}

impl ReqwestMetricsHttp {
    pub fn new() -> Self {
        let client = reqwest::Client::builder()
            .user_agent("ZenithGrid/1.0")
            .build()
            .expect("reqwest client");
        Self { client }
    }
}

impl Default for ReqwestMetricsHttp {
    fn default() -> Self {
        Self::new()
    }
}

impl MetricsHttp for ReqwestMetricsHttp {
    async fn get(&self, url: &str, timeout_secs: u64) -> Result<(u16, String), String> {
        let resp = self
            .client
            .get(url)
            .timeout(Duration::from_secs(timeout_secs))
            .send()
            .await
            .map_err(|e| e.to_string())?;
        let status = resp.status().as_u16();
        let text = resp.text().await.map_err(|e| e.to_string())?;
        Ok((status, text))
    }
}

/// Injected time. `now` is `utcnow()`; `local` fixes the host's local offset
/// (None = the real system zone) for the two Python spots that use local time.
#[derive(Clone, Copy)]
pub struct Clock {
    pub now: NaiveDateTime,
    pub local: Option<FixedOffset>,
}

impl Clock {
    pub fn system() -> Self {
        Self {
            now: utcnow(),
            local: None,
        }
    }

    /// `datetime.fromtimestamp(ts)` (naive, local).
    fn local_from_ts(&self, ts: i64) -> Option<NaiveDateTime> {
        match self.local {
            Some(off) => off.timestamp_opt(ts, 0).single().map(|d| d.naive_local()),
            None => Local.timestamp_opt(ts, 0).single().map(|d| d.naive_local()),
        }
    }

    /// `datetime.now()` (naive, local).
    fn local_now(&self) -> NaiveDateTime {
        let ts = Utc.from_utc_datetime(&self.now).timestamp();
        self.local_from_ts(ts).unwrap_or(self.now)
    }

    /// `int(utcnow().timestamp())`: naive UTC treated as local time.
    fn naive_now_as_local_ts(&self) -> i64 {
        let r = match self.local {
            Some(off) => off
                .from_local_datetime(&self.now)
                .earliest()
                .map(|d| d.timestamp()),
            None => Local
                .from_local_datetime(&self.now)
                .earliest()
                .map(|d| d.timestamp()),
        };
        r.unwrap_or_else(|| self.now.and_utc().timestamp())
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Metric {
    FearGreed,
    BlockHeight,
    UsDebt,
    BtcDominance,
    Altseason,
    StablecoinMcap,
    Mempool,
    HashRate,
    Lightning,
    Ath,
    BtcRsi,
}

impl Metric {
    /// Cache file (`news_cache.py` `*_CACHE_FILE`).
    pub fn cache_file(self) -> &'static str {
        match self {
            Metric::FearGreed => "fear_greed_cache.json",
            Metric::BlockHeight => "block_height_cache.json",
            Metric::UsDebt => "us_debt_cache.json",
            Metric::BtcDominance => "btc_dominance_cache.json",
            Metric::Altseason => "altseason_cache.json",
            Metric::StablecoinMcap => "stablecoin_mcap_cache.json",
            Metric::Mempool => "mempool_cache.json",
            Metric::HashRate => "hash_rate_cache.json",
            Metric::Lightning => "lightning_cache.json",
            Metric::Ath => "ath_cache.json",
            Metric::BtcRsi => "btc_rsi_cache.json",
        }
    }

    /// Cache TTL: FEAR_GREED 60 min, BLOCK_HEIGHT 10 min, US_DEBT 24 h, the
    /// rest MARKET_METRICS 15 min.
    pub fn ttl_secs(self) -> i64 {
        match self {
            Metric::FearGreed => 3_600,
            Metric::BlockHeight => 600,
            Metric::UsDebt => 86_400,
            _ => 900,
        }
    }
}

/// A successful fetch: the cache JSON and the snapshot rows to record.
#[derive(Debug, Clone)]
pub struct Fetched {
    pub cache: Value,
    pub snapshots: Vec<(&'static str, f64)>,
}

// ---------------------------------------------------------------------------
// Python numeric semantics (int stays int, float stays float)
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Copy)]
enum Num {
    I(i64),
    F(f64),
}

impl Num {
    fn of(v: &Value) -> FetchResult<Num> {
        if let Some(i) = v.as_i64() {
            Ok(Num::I(i))
        } else if let Some(f) = v.as_f64() {
            Ok(Num::F(f))
        } else {
            bad("non-numeric value")
        }
    }

    fn f(self) -> f64 {
        match self {
            Num::I(i) => i as f64,
            Num::F(f) => f,
        }
    }

    fn add(self, o: Num) -> Num {
        match (self, o) {
            (Num::I(a), Num::I(b)) => a.checked_add(b).map_or(Num::F(a as f64 + b as f64), Num::I),
            _ => Num::F(self.f() + o.f()),
        }
    }

    fn sub(self, o: Num) -> Num {
        match (self, o) {
            (Num::I(a), Num::I(b)) => a.checked_sub(b).map_or(Num::F(a as f64 - b as f64), Num::I),
            _ => Num::F(self.f() - o.f()),
        }
    }

    fn mul(self, o: Num) -> Num {
        match (self, o) {
            (Num::I(a), Num::I(b)) => a.checked_mul(b).map_or(Num::F(a as f64 * b as f64), Num::I),
            _ => Num::F(self.f() * o.f()),
        }
    }

    fn gt(self, o: Num) -> bool {
        match (self, o) {
            (Num::I(a), Num::I(b)) => a > b,
            _ => self.f() > o.f(),
        }
    }

    /// `round(x, nd)`: ints stay ints.
    fn round(self, nd: usize) -> Num {
        match self {
            Num::I(i) => Num::I(i),
            Num::F(f) => Num::F(py_round(f, nd)),
        }
    }

    fn val(self) -> Value {
        match self {
            Num::I(i) => json!(i),
            Num::F(f) => Value::from(f),
        }
    }
}

/// `float(x)`: numbers and numeric strings.
fn py_float(v: &Value) -> FetchResult<f64> {
    match v {
        Value::Number(n) => n.as_f64().ok_or_else(|| FetchError("bad float".into())),
        Value::String(s) => s.trim().parse::<f64>().or_else(|_| bad("bad float string")),
        _ => bad("not float-able"),
    }
}

/// `int(x)`: ints, floats (truncating) and integer strings.
fn py_int(v: &Value) -> FetchResult<i64> {
    match v {
        Value::Number(n) => n
            .as_i64()
            .or_else(|| n.as_f64().map(|f| f.trunc() as i64))
            .ok_or_else(|| FetchError("bad int".into())),
        Value::String(s) => s.trim().parse::<i64>().or_else(|_| bad("bad int string")),
        _ => bad("not int-able"),
    }
}

/// Python truthiness for the JSON values the fetchers branch on.
fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// `d.get(key)` on something that must be a dict (else Python raises).
fn get<'a>(d: &'a Value, key: &str) -> FetchResult<Option<&'a Value>> {
    match d {
        Value::Object(m) => Ok(m.get(key)),
        _ => bad("not a dict"),
    }
}

fn get_or<'a>(d: &'a Value, key: &str, default: &'a Value) -> FetchResult<&'a Value> {
    Ok(get(d, key)?.unwrap_or(default))
}

/// `d.get(key, 0)` kept as the raw JSON value (pass-through fields).
fn raw_or0(d: &Value, key: &str) -> FetchResult<Value> {
    Ok(get(d, key)?.cloned().unwrap_or(json!(0)))
}

/// `d.get(key, 0)` as a number (value is then used in arithmetic).
fn num_or0(d: &Value, key: &str) -> FetchResult<Num> {
    match get(d, key)? {
        None => Ok(Num::I(0)),
        Some(v) => Num::of(v),
    }
}

/// `x or 0` then numeric (None / 0 / "" collapse to int 0).
fn num_or_zero_falsy(v: Option<&Value>) -> FetchResult<Num> {
    match v {
        None => Ok(Num::I(0)),
        Some(v) if !truthy(v) => Ok(Num::I(0)),
        Some(v) => Num::of(v),
    }
}

/// `d.get(a, {}).get(b, 0)` where the inner dict is a dict.
fn nested_num_or0(d: &Value, a: &str, b: &str) -> FetchResult<Num> {
    let empty = Value::Object(Map::new());
    let inner = get_or(d, a, &empty)?;
    num_or0(inner, b)
}

fn json_body(text: &str) -> FetchResult<Value> {
    serde_json::from_str(text).or_else(|_| bad("invalid JSON"))
}

fn arr(v: &Value) -> FetchResult<&Vec<Value>> {
    v.as_array().map_or_else(|| bad("not a list"), Ok)
}

async fn ok_json<H: MetricsHttp>(http: &H, url: &str, secs: u64) -> FetchResult<Option<Value>> {
    let (status, text) = http.get(url, secs).await.map_err(FetchError)?;
    if status != 200 {
        return Ok(None);
    }
    Ok(Some(json_body(&text)?))
}

async fn require_json<H: MetricsHttp>(
    http: &H,
    url: &str,
    secs: u64,
    what: &str,
) -> FetchResult<Value> {
    ok_json(http, url, secs)
        .await?
        .map_or_else(|| bad(what), Ok)
}

fn iso(dt: &NaiveDateTime) -> Value {
    Value::String(isoformat(dt))
}

// ---------------------------------------------------------------------------
// Fetchers
// ---------------------------------------------------------------------------

pub async fn fetch_btc_block_height<H: MetricsHttp>(
    http: &H,
    clock: Clock,
) -> FetchResult<Fetched> {
    let (status, text) = http
        .get("https://blockchain.info/q/getblockcount", 10)
        .await
        .map_err(FetchError)?;
    if status != 200 {
        return bad("Block height API unavailable");
    }
    let height: i64 = text
        .trim()
        .parse()
        .or_else(|_| bad("Invalid block height response"))?;
    let now = iso(&clock.now);
    Ok(Fetched {
        cache: json!({"height": height, "timestamp": now, "cached_at": now}),
        snapshots: vec![],
    })
}

const DEFAULT_DEBT_RATE: f64 = 31710.0;

/// 7-day weighted-average rate of change (weights 3,2,2,1,...).
fn debt_rate(records: &[Value]) -> FetchResult<f64> {
    let mut rates = Vec::new();
    for pair in records.windows(2) {
        let (curr, prev) = (&pair[0], &pair[1]);
        let curr_debt = py_float(get_or(curr, "tot_pub_debt_out_amt", &json!(0))?)?;
        let prev_debt = py_float(get_or(prev, "tot_pub_debt_out_amt", &json!(0))?)?;
        let empty = json!("");
        let curr_date = get_or(curr, "record_date", &empty)?;
        let prev_date = get_or(prev, "record_date", &empty)?;
        if truthy(prev_date) && truthy(curr_date) {
            let d1 = parse_ymd(curr_date)?;
            let d2 = parse_ymd(prev_date)?;
            let days = (d1 - d2).num_days();
            if days > 0 {
                let rate = (curr_debt - prev_debt) / (days * 24 * 60 * 60) as f64;
                if rate > 0.0 {
                    rates.push(rate);
                }
            }
        }
    }
    if rates.is_empty() {
        return Ok(DEFAULT_DEBT_RATE);
    }
    let (mut weighted, mut total) = (0.0f64, 0i64);
    for (i, r) in rates.iter().enumerate() {
        let w: i64 = if i < 1 {
            3
        } else if i < 3 {
            2
        } else {
            1
        };
        weighted += r * w as f64;
        total += w;
    }
    Ok(weighted / total as f64)
}

fn parse_ymd(v: &Value) -> FetchResult<NaiveDate> {
    let s = v.as_str().map_or_else(|| bad("date not a string"), Ok)?;
    NaiveDate::parse_from_str(s, "%Y-%m-%d").or_else(|_| bad("bad date"))
}

/// FRED GDP in dollars; every failure falls back (Python swallows them).
async fn fred_gdp<H: MetricsHttp>(http: &H) -> f64 {
    const FALLBACK: f64 = 28_000_000_000_000.0;
    let url = "https://api.stlouisfed.org/fred/series/observations\
               ?series_id=GDP&api_key=DEMO_KEY&file_type=json&sort_order=desc&limit=1";
    let parsed = async {
        let Some(data) = ok_json(http, url, 10).await? else {
            return Ok::<Option<f64>, FetchError>(None);
        };
        let empty = json!([]);
        let obs = get_or(&data, "observations", &empty)?;
        if !truthy(obs) {
            return Ok(None);
        }
        let first = obs.get(0).map_or_else(|| bad("observations"), Ok)?;
        let billions = py_float(get_or(first, "value", &json!(28000))?)?;
        Ok(Some(billions * 1_000_000_000.0))
    }
    .await;
    parsed.ok().flatten().unwrap_or(FALLBACK)
}

/// Debt ceiling note/amount/headroom from the first `DEBT_CEILING_HISTORY` entry.
fn debt_ceiling(total_debt: f64) -> FetchResult<(Value, bool, Value, Value)> {
    let history = crate::routes::news_static::DATA
        .get("debt_history")
        .and_then(Value::as_array);
    let Some(latest) = history.and_then(|h| h.first()) else {
        return Ok((Value::Null, false, Value::Null, Value::Null));
    };
    let suspended = truthy(get_or(latest, "suspended", &json!(false))?);
    let mut note = get_or(latest, "note", &json!(""))?.clone();
    let (mut ceiling, mut headroom) = (Value::Null, Value::Null);
    if suspended {
        if let Some(end) = get(latest, "suspension_end")?.filter(|v| truthy(v)) {
            let end_s = end.as_str().map_or_else(|| end.to_string(), str::to_string);
            note = Value::String(format!("Suspended until {end_s}"));
        }
    } else if let Some(amt) = get(latest, "amount_trillion")?.filter(|v| truthy(v)) {
        let c = Num::of(amt)?.mul(Num::I(1_000_000_000_000));
        ceiling = c.val();
        headroom = c.sub(Num::F(total_debt)).val();
    }
    Ok((ceiling, suspended, note, headroom))
}

pub async fn fetch_us_debt<H: MetricsHttp>(http: &H, clock: Clock) -> FetchResult<Fetched> {
    let debt_url = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/\
                    v2/accounting/od/debt_to_penny?sort=-record_date&page[size]=8";
    let (status, text) = http.get(debt_url, 15).await.map_err(FetchError)?;
    if status != 200 {
        return bad("Treasury API unavailable");
    }
    let data = json_body(&text)?;
    let empty = json!([]);
    let records = arr(get_or(&data, "data", &empty)?)?;
    let Some(latest) = records.first() else {
        return bad("No debt data available");
    };
    let total_debt = py_float(get_or(latest, "tot_pub_debt_out_amt", &json!(0))?)?;
    let record_date = get_or(latest, "record_date", &json!(""))?.clone();
    let debt_per_second = if records.len() >= 2 {
        debt_rate(records)?
    } else {
        DEFAULT_DEBT_RATE
    };
    let gdp = fred_gdp(http).await;
    let ratio = if gdp > 0.0 {
        Num::F(total_debt / gdp * 100.0)
    } else {
        Num::I(0)
    };
    let (ceiling, suspended, note, headroom) = debt_ceiling(total_debt)?;
    let now = clock.now;
    Ok(Fetched {
        cache: json!({
            "total_debt": total_debt,
            "debt_per_second": debt_per_second,
            "gdp": gdp,
            "debt_to_gdp_ratio": ratio.round(2).val(),
            "record_date": record_date,
            "cached_at": iso(&now),
            "cache_expires_at": iso(&(now + chrono::Duration::hours(24))),
            "debt_ceiling": ceiling,
            "debt_ceiling_suspended": suspended,
            "debt_ceiling_note": note,
            "headroom": headroom,
        }),
        snapshots: vec![],
    })
}

pub async fn fetch_fear_greed<H: MetricsHttp>(http: &H, clock: Clock) -> FetchResult<Fetched> {
    let data = require_json(
        http,
        "https://api.alternative.me/fng/",
        10,
        "Fear/Greed API unavailable",
    )
    .await?;
    let fng = match get(&data, "data")? {
        None => Value::Object(Map::new()),
        Some(Value::Array(a)) => a.first().cloned().map_or_else(|| bad("empty data"), Ok)?,
        Some(_) => return bad("data not a list"),
    };
    let value = py_int(get_or(&fng, "value", &json!(50))?)?;
    let ts = py_int(get_or(&fng, "timestamp", &json!(0))?)?;
    let local = clock
        .local_from_ts(ts)
        .map_or_else(|| bad("bad timestamp"), Ok)?;
    let now = clock.now;
    Ok(Fetched {
        cache: json!({
            "data": {
                "value": value,
                "value_classification": get_or(&fng, "value_classification", &json!("Neutral"))?.clone(),
                "timestamp": iso(&local),
                "time_until_update": get(&fng, "time_until_update")?.cloned().unwrap_or(Value::Null),
            },
            "cached_at": iso(&now),
            "cache_expires_at": iso(&(now + chrono::Duration::minutes(60))),
        }),
        snapshots: vec![("fear_greed", value as f64)],
    })
}

pub async fn fetch_btc_dominance<H: MetricsHttp>(http: &H, clock: Clock) -> FetchResult<Fetched> {
    let data = require_json(
        http,
        "https://api.coingecko.com/api/v3/global",
        15,
        "CoinGecko API unavailable",
    )
    .await?;
    let empty = json!({});
    let g = get_or(&data, "data", &empty)?;
    let btc = nested_num_or0(g, "market_cap_percentage", "btc")?;
    let eth = nested_num_or0(g, "market_cap_percentage", "eth")?;
    let total = nested_num_or0(g, "total_market_cap", "usd")?;
    let btc_r = btc.round(2);
    let others = Num::I(100).sub(btc).sub(eth).round(2);
    Ok(Fetched {
        cache: json!({
            "btc_dominance": btc_r.val(),
            "eth_dominance": eth.round(2).val(),
            "others_dominance": others.val(),
            "total_market_cap": total.val(),
            "cached_at": iso(&clock.now),
        }),
        snapshots: vec![
            ("btc_dominance", btc_r.f()),
            ("total_market_cap", total.f()),
        ],
    })
}

const STABLES: [&str; 4] = ["tether", "usd-coin", "dai", "binance-usd"];

pub async fn fetch_altseason<H: MetricsHttp>(http: &H, clock: Clock) -> FetchResult<Fetched> {
    let url = "https://api.coingecko.com/api/v3/coins/markets\
               ?vs_currency=usd&order=market_cap_desc&per_page=51\
               &sparkline=false&price_change_percentage=30d";
    let data = require_json(http, url, 20, "CoinGecko API unavailable").await?;
    let key = "price_change_percentage_30d_in_currency";
    let mut btc_change = Num::I(0);
    let mut alts: Vec<&Value> = Vec::new();
    for coin in arr(&data)? {
        let id = get(coin, "id")?;
        if id.and_then(Value::as_str) == Some("bitcoin") {
            btc_change = num_or_zero_falsy(get(coin, key)?)?;
        } else if !id
            .and_then(Value::as_str)
            .is_some_and(|s| STABLES.contains(&s))
        {
            alts.push(coin);
        }
    }
    let mut outperformers = 0i64;
    for coin in alts.iter().take(50) {
        if num_or_zero_falsy(get(coin, key)?)?.gt(btc_change) {
            outperformers += 1;
        }
    }
    let total = alts.len().min(50) as i64;
    let index = if total > 0 {
        (outperformers as f64 / total as f64 * 100.0).round_ties_even() as i64
    } else {
        50
    };
    let season = if index >= 75 {
        "Altcoin Season"
    } else if index <= 25 {
        "Bitcoin Season"
    } else {
        "Neutral"
    };
    Ok(Fetched {
        cache: json!({
            "altseason_index": index,
            "season": season,
            "outperformers": outperformers,
            "total_altcoins": total,
            "btc_30d_change": btc_change.round(2).val(),
            "cached_at": iso(&clock.now),
        }),
        snapshots: vec![("altseason_index", index as f64)],
    })
}

pub async fn fetch_stablecoin_mcap<H: MetricsHttp>(http: &H, clock: Clock) -> FetchResult<Fetched> {
    let url = "https://api.coingecko.com/api/v3/coins/markets\
               ?vs_currency=usd&category=stablecoins&order=market_cap_desc\
               &per_page=20&sparkline=false";
    let data = require_json(http, url, 15, "CoinGecko API unavailable").await?;
    let coins = arr(&data)?;
    let mut total = Num::I(0);
    for c in coins {
        total = total.add(num_or_zero_falsy(get(c, "market_cap")?)?);
    }
    let (mut usdt, mut usdc, mut dai, mut others) = (Num::I(0), Num::I(0), Num::I(0), Num::I(0));
    for c in coins {
        let mcap = num_or_zero_falsy(get(c, "market_cap")?)?;
        match get_or(c, "id", &json!(""))?.as_str() {
            Some("tether") => usdt = mcap,
            Some("usd-coin") => usdc = mcap,
            Some("dai") => dai = mcap,
            _ => others = others.add(mcap),
        }
    }
    Ok(Fetched {
        cache: json!({
            "total_stablecoin_mcap": total.val(),
            "usdt_mcap": usdt.val(),
            "usdc_mcap": usdc.val(),
            "dai_mcap": dai.val(),
            "others_mcap": others.val(),
            "cached_at": iso(&clock.now),
        }),
        snapshots: vec![("stablecoin_mcap", total.f())],
    })
}

pub async fn fetch_mempool<H: MetricsHttp>(http: &H, clock: Clock) -> FetchResult<Fetched> {
    let mempool = require_json(
        http,
        "https://mempool.space/api/mempool",
        15,
        "Mempool API unavailable",
    )
    .await?;
    let fees = ok_json(http, "https://mempool.space/api/v1/fees/recommended", 15)
        .await?
        .unwrap_or_else(
            || json!({"fastestFee": 0, "halfHourFee": 0, "hourFee": 0, "economyFee": 0}),
        );
    let count = num_or0(&mempool, "count")?;
    let congestion = if count.gt(Num::I(50_000)) {
        "High"
    } else if count.gt(Num::I(20_000)) {
        "Medium"
    } else {
        "Low"
    };
    let tx_count = raw_or0(&mempool, "count")?;
    Ok(Fetched {
        cache: json!({
            "tx_count": tx_count,
            "vsize": raw_or0(&mempool, "vsize")?,
            "total_fee": raw_or0(&mempool, "total_fee")?,
            "fee_fastest": raw_or0(&fees, "fastestFee")?,
            "fee_half_hour": raw_or0(&fees, "halfHourFee")?,
            "fee_hour": raw_or0(&fees, "hourFee")?,
            "fee_economy": raw_or0(&fees, "economyFee")?,
            "congestion": congestion,
            "cached_at": iso(&clock.now),
        }),
        snapshots: vec![("mempool_tx_count", count.f())],
    })
}

pub async fn fetch_hash_rate<H: MetricsHttp>(http: &H, clock: Clock) -> FetchResult<Fetched> {
    let data = require_json(
        http,
        "https://mempool.space/api/v1/mining/hashrate/3d",
        15,
        "Mempool API unavailable",
    )
    .await?;
    let empty = json!([]);
    let hashrates = arr(get_or(&data, "hashrates", &empty)?)?;
    // `hash_rate_eh = 0` (int) when there are no samples, else a float.
    let hash_rate_eh = match hashrates.last() {
        Some(last) => Num::F(num_or0(last, "avgHashrate")?.f() / 1e18),
        None => Num::I(0),
    };
    let difficulty = match ok_json(
        http,
        "https://mempool.space/api/v1/difficulty-adjustment",
        15,
    )
    .await?
    {
        None => Num::I(0),
        Some(d) => num_or0(&d, "difficultyChange")?,
    };
    let eh = hash_rate_eh.round(2);
    Ok(Fetched {
        cache: json!({
            "hash_rate_eh": eh.val(),
            "difficulty": difficulty.val(),
            "difficulty_t": difficulty.round(2).val(),
            "cached_at": iso(&clock.now),
        }),
        snapshots: vec![("hash_rate", eh.f())],
    })
}

pub async fn fetch_lightning<H: MetricsHttp>(http: &H, clock: Clock) -> FetchResult<Fetched> {
    let resp = require_json(
        http,
        "https://mempool.space/api/v1/lightning/statistics/latest",
        15,
        "Lightning API unavailable",
    )
    .await?;
    let data = get(&resp, "latest")?.unwrap_or(&resp);
    let cap_btc = py_round(num_or0(data, "total_capacity")?.f() / 100_000_000.0, 2);
    Ok(Fetched {
        cache: json!({
            "channel_count": raw_or0(data, "channel_count")?,
            "node_count": raw_or0(data, "node_count")?,
            "total_capacity_btc": cap_btc,
            "avg_capacity_sats": raw_or0(data, "avg_capacity")?,
            "avg_fee_rate": raw_or0(data, "avg_fee_rate")?,
            "cached_at": iso(&clock.now),
        }),
        snapshots: vec![("lightning_capacity", cap_btc)],
    })
}

/// `(now - ath_date).days` for `datetime.fromisoformat(s.replace("Z","+00:00"))`.
fn days_since(ath_date: &str, clock: Clock) -> Option<i64> {
    let s = ath_date.replace('Z', "+00:00");
    let micros = if let Ok(dt) = chrono::DateTime::parse_from_rfc3339(&s) {
        (clock.now.and_utc() - dt.with_timezone(&Utc)).num_microseconds()?
    } else {
        let naive = NaiveDateTime::parse_from_str(&s, "%Y-%m-%dT%H:%M:%S%.f")
            .or_else(|_| NaiveDateTime::parse_from_str(&s, "%Y-%m-%d %H:%M:%S%.f"))
            .or_else(|_| {
                NaiveDate::parse_from_str(&s, "%Y-%m-%d").map(|d| d.and_hms_opt(0, 0, 0).unwrap())
            })
            .ok()?;
        (clock.local_now() - naive).num_microseconds()?
    };
    Some(micros.div_euclid(86_400_000_000))
}

pub async fn fetch_ath<H: MetricsHttp>(http: &H, clock: Clock) -> FetchResult<Fetched> {
    let url = "https://api.coingecko.com/api/v3/coins/bitcoin\
               ?localization=false&tickers=false&market_data=true\
               &community_data=false&developer_data=false";
    let data = require_json(http, url, 15, "CoinGecko API unavailable").await?;
    let empty = json!({});
    let md = get_or(&data, "market_data", &empty)?;
    let price = nested_num_or0(md, "current_price", "usd")?;
    let ath = nested_num_or0(md, "ath", "usd")?;
    let date_v = {
        let inner = get_or(md, "ath_date", &empty)?;
        get_or(inner, "usd", &json!(""))?.clone()
    };
    let change = nested_num_or0(md, "ath_change_percentage", "usd")?;
    let days = if truthy(&date_v) {
        let s = date_v.as_str().map_or_else(|| bad("ath_date type"), Ok)?;
        days_since(s, clock).unwrap_or(0)
    } else {
        0
    };
    let date10: String = date_v.as_str().unwrap_or("").chars().take(10).collect();
    let recovery = if change.f() < 0.0 {
        Num::I(100).add(change).round(2)
    } else {
        Num::I(100)
    };
    Ok(Fetched {
        cache: json!({
            "current_price": price.round(2).val(),
            "ath": ath.round(2).val(),
            "ath_date": date10,
            "days_since_ath": days,
            "drawdown_pct": change.round(2).val(),
            "recovery_pct": recovery.val(),
            "cached_at": iso(&clock.now),
        }),
        snapshots: vec![],
    })
}

/// `IndicatorCalculator.calculate_rsi` (Wilder smoothing).
pub fn calculate_rsi(prices: &[f64], period: usize) -> Option<f64> {
    if prices.len() < period + 1 {
        return None;
    }
    let changes: Vec<f64> = prices.windows(2).map(|w| w[1] - w[0]).collect();
    let gains: Vec<f64> = changes
        .iter()
        .map(|c| if *c > 0.0 { *c } else { 0.0 })
        .collect();
    let losses: Vec<f64> = changes
        .iter()
        .map(|c| if *c < 0.0 { -*c } else { 0.0 })
        .collect();
    let p = period as f64;
    let mut avg_gain = gains[..period].iter().sum::<f64>() / p;
    let mut avg_loss = losses[..period].iter().sum::<f64>() / p;
    for i in period..gains.len() {
        avg_gain = (avg_gain * (p - 1.0) + gains[i]) / p;
        avg_loss = (avg_loss * (p - 1.0) + losses[i]) / p;
    }
    if avg_loss == 0.0 {
        return Some(100.0);
    }
    Some(100.0 - 100.0 / (1.0 + avg_gain / avg_loss))
}

pub async fn fetch_btc_rsi<H: MetricsHttp>(http: &H, clock: Clock) -> FetchResult<Fetched> {
    let now_ts = clock.naive_now_as_local_ts();
    let start = now_ts - 25 * 24 * 60 * 60;
    let url = format!(
        "https://api.coinbase.com/api/v3/brokerage/market/products/BTC-USD/candles\
         ?start={start}&end={now_ts}&granularity=ONE_DAY"
    );
    let data = require_json(http, &url, 15, "Coinbase API unavailable").await?;
    let empty = json!([]);
    let candles = arr(get_or(&data, "candles", &empty)?)?;
    if candles.len() < 15 {
        return bad("Not enough candle data for RSI");
    }
    let mut keyed: Vec<(i64, &Value)> = Vec::new();
    for c in candles {
        let start = c.get("start").map_or_else(|| bad("candle start"), Ok)?;
        keyed.push((py_int(start)?, c));
    }
    keyed.sort_by_key(|(k, _)| *k);
    let mut closes = Vec::new();
    for (_, c) in &keyed {
        closes.push(py_float(
            c.get("close").map_or_else(|| bad("candle close"), Ok)?,
        )?);
    }
    let rsi = py_round(
        calculate_rsi(&closes, 14).map_or_else(|| bad("RSI calculation failed"), Ok)?,
        2,
    );
    let zone = if rsi < 30.0 {
        "oversold"
    } else if rsi > 70.0 {
        "overbought"
    } else {
        "neutral"
    };
    Ok(Fetched {
        cache: json!({
            "rsi": rsi,
            "zone": zone,
            "cached_at": iso(&clock.now),
            "cache_expires_at": iso(&(clock.now + chrono::Duration::minutes(15))),
        }),
        snapshots: vec![("btc_rsi", rsi)],
    })
}

pub async fn fetch<H: MetricsHttp>(metric: Metric, http: &H, clock: Clock) -> FetchResult<Fetched> {
    match metric {
        Metric::FearGreed => fetch_fear_greed(http, clock).await,
        Metric::BlockHeight => fetch_btc_block_height(http, clock).await,
        Metric::UsDebt => fetch_us_debt(http, clock).await,
        Metric::BtcDominance => fetch_btc_dominance(http, clock).await,
        Metric::Altseason => fetch_altseason(http, clock).await,
        Metric::StablecoinMcap => fetch_stablecoin_mcap(http, clock).await,
        Metric::Mempool => fetch_mempool(http, clock).await,
        Metric::HashRate => fetch_hash_rate(http, clock).await,
        Metric::Lightning => fetch_lightning(http, clock).await,
        Metric::Ath => fetch_ath(http, clock).await,
        Metric::BtcRsi => fetch_btc_rsi(http, clock).await,
    }
}

// ---------------------------------------------------------------------------
// Cache orchestration (the Python router's cache -> fetch -> stale flow)
// ---------------------------------------------------------------------------

/// `json.dump(data, f, indent=2)` to the repo-root cache file. Written via a
/// temp file + rename so a concurrent reader never sees a half-written file.
pub fn save_cache(dir: &Path, file: &str, data: &Value) -> std::io::Result<()> {
    let body = serde_json::to_string_pretty(data).map_err(std::io::Error::other)?;
    let tmp = dir.join(format!(".{file}.tmp"));
    std::fs::write(&tmp, body)?;
    std::fs::rename(&tmp, dir.join(file))
}

#[derive(Debug)]
pub struct Resolved {
    /// The cache JSON to serve; `None` means the endpoint's 503.
    pub value: Option<Value>,
    /// Snapshot rows to record (only after a live fetch).
    pub snapshots: Vec<(&'static str, f64)>,
}

/// Fresh cache, else live fetch (cache written), else stale cache, else none.
pub async fn resolve<H: MetricsHttp>(
    http: &H,
    dir: &Path,
    clock: Clock,
    metric: Metric,
) -> Resolved {
    let file = metric.cache_file();
    if let Some(cache) = fresh_cache_in(dir, file, metric.ttl_secs()) {
        return Resolved {
            value: Some(cache),
            snapshots: vec![],
        };
    }
    match fetch(metric, http, clock).await {
        Ok(f) => {
            if let Err(e) = save_cache(dir, file, &f.cache) {
                tracing::error!("Failed to save {file}: {e}");
            }
            Resolved {
                value: Some(f.cache),
                snapshots: f.snapshots,
            }
        }
        Err(e) => {
            tracing::warn!("{metric:?} upstream unavailable: {}", e.0);
            // Python's stale loader: valid JSON with a parseable cached_at.
            let stale = read_cache_file_in(dir, file).filter(|c| parse_cached_at(c).is_some());
            Resolved {
                value: stale,
                snapshots: vec![],
            }
        }
    }
}

/// `/btc-supply`: fresh block-height cache, else ONE fetch, no stale fallback.
pub async fn resolve_block_height_no_stale<H: MetricsHttp>(
    http: &H,
    dir: &Path,
    clock: Clock,
) -> Resolved {
    let file = Metric::BlockHeight.cache_file();
    if let Some(cache) = fresh_cache_in(dir, file, Metric::BlockHeight.ttl_secs()) {
        return Resolved {
            value: Some(cache),
            snapshots: vec![],
        };
    }
    match fetch_btc_block_height(http, clock).await {
        Ok(f) => {
            if let Err(e) = save_cache(dir, file, &f.cache) {
                tracing::error!("Failed to save {file}: {e}");
            }
            Resolved {
                value: Some(f.cache),
                snapshots: vec![],
            }
        }
        Err(e) => {
            tracing::warn!("fetch_btc_block_height failed: {}", e.0);
            Resolved {
                value: None,
                snapshots: vec![],
            }
        }
    }
}

// ---------------------------------------------------------------------------
// metric_snapshots (record + hourly-guarded 90-day prune)
// ---------------------------------------------------------------------------

const MAX_PENDING_METRIC_TASKS: usize = 50;
const PRUNE_INTERVAL: Duration = Duration::from_secs(3600);
const PRUNE_DAYS: i64 = 90;

static PENDING: AtomicUsize = AtomicUsize::new(0);
static LAST_PRUNE: OnceLock<Mutex<Option<Instant>>> = OnceLock::new();

/// Fire-and-forget bounded task (Python `_fire_and_forget_metric`: dropped
/// under backpressure).
fn spawn_bounded<F: std::future::Future<Output = ()> + Send + 'static>(fut: F) {
    if PENDING.load(Ordering::SeqCst) >= MAX_PENDING_METRIC_TASKS {
        return;
    }
    PENDING.fetch_add(1, Ordering::SeqCst);
    tokio::spawn(async move {
        fut.await;
        PENDING.fetch_sub(1, Ordering::SeqCst);
    });
}

/// Record snapshot rows after a live fetch (errors are logged only).
pub fn spawn_snapshots(db: &sqlx::PgPool, snaps: Vec<(&'static str, f64)>) {
    for (name, value) in snaps {
        let db = db.clone();
        spawn_bounded(async move {
            let r = sqlx::query(
                "INSERT INTO reporting.metric_snapshots (metric_name, value, recorded_at) \
                 VALUES ($1, $2, $3)",
            )
            .bind(name)
            .bind(value)
            .bind(utcnow())
            .execute(&db)
            .await;
            if let Err(e) = r {
                tracing::warn!("Failed to record metric snapshot {name}: {e}");
            }
        });
    }
}

/// Delete snapshots older than 90 days, at most once per hour.
pub fn spawn_prune(db: &sqlx::PgPool) {
    {
        let mut last = LAST_PRUNE.get_or_init(|| Mutex::new(None)).lock().unwrap();
        if last.is_some_and(|t| t.elapsed() < PRUNE_INTERVAL) {
            return;
        }
        *last = Some(Instant::now());
    }
    let db = db.clone();
    spawn_bounded(async move {
        let cutoff = utcnow() - chrono::Duration::days(PRUNE_DAYS);
        if let Err(e) = sqlx::query("DELETE FROM reporting.metric_snapshots WHERE recorded_at < $1")
            .bind(cutoff)
            .execute(&db)
            .await
        {
            tracing::warn!("Failed to prune old snapshots: {e}");
        }
    });
}

/// Shared production transport.
pub fn shared_http() -> &'static ReqwestMetricsHttp {
    static HTTP: OnceLock<ReqwestMetricsHttp> = OnceLock::new();
    HTTP.get_or_init(ReqwestMetricsHttp::new)
}

/// Replays recorded upstream responses by URL (no sockets). Public so the
/// golden integration test can use it.
pub struct RecordedHttp {
    pub responses: HashMap<String, (u16, String)>,
    pub seen: Mutex<Vec<String>>,
}

impl RecordedHttp {
    pub fn new(responses: HashMap<String, (u16, String)>) -> Self {
        Self {
            responses,
            seen: Mutex::new(Vec::new()),
        }
    }
}

impl MetricsHttp for RecordedHttp {
    async fn get(&self, url: &str, _timeout_secs: u64) -> Result<(u16, String), String> {
        self.seen.lock().unwrap().push(url.to_string());
        self.responses
            .get(url)
            .cloned()
            .ok_or_else(|| format!("no recording for {url}"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmpdir(tag: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("zenith-nm-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    fn http(url: &str, status: u16, body: &str) -> RecordedHttp {
        RecordedHttp::new(HashMap::from([(
            url.to_string(),
            (status, body.to_string()),
        )]))
    }

    const BH: &str = "https://blockchain.info/q/getblockcount";

    fn write(dir: &Path, file: &str, v: &Value) {
        std::fs::write(dir.join(file), v.to_string()).unwrap();
    }

    #[tokio::test]
    async fn fresh_cache_is_served_without_fetching() {
        let dir = tmpdir("fresh");
        let cached = json!({"height": 1, "timestamp": "t", "cached_at": isoformat(&utcnow())});
        write(&dir, "block_height_cache.json", &cached);
        let h = http(BH, 200, "999");
        let r = resolve(&h, &dir, Clock::system(), Metric::BlockHeight).await;
        assert_eq!(r.value, Some(cached));
        assert!(h.seen.lock().unwrap().is_empty());
    }

    #[tokio::test]
    async fn expired_cache_triggers_fetch_and_rewrites_file() {
        let dir = tmpdir("expired");
        let old = utcnow() - chrono::Duration::minutes(11);
        write(
            &dir,
            "block_height_cache.json",
            &json!({"height": 1, "cached_at": isoformat(&old)}),
        );
        let h = http(BH, 200, "850000\n");
        let r = resolve(&h, &dir, Clock::system(), Metric::BlockHeight).await;
        assert_eq!(r.value.as_ref().unwrap()["height"], 850000);
        let on_disk: Value = serde_json::from_str(
            &std::fs::read_to_string(dir.join("block_height_cache.json")).unwrap(),
        )
        .unwrap();
        assert_eq!(on_disk["height"], 850000);
    }

    #[tokio::test]
    async fn upstream_failure_serves_stale_cache() {
        let dir = tmpdir("stale");
        let old = utcnow() - chrono::Duration::hours(3);
        let stale = json!({"height": 7, "timestamp": "t", "cached_at": isoformat(&old)});
        write(&dir, "block_height_cache.json", &stale);
        let h = http(BH, 500, "");
        let r = resolve(&h, &dir, Clock::system(), Metric::BlockHeight).await;
        assert_eq!(r.value, Some(stale));
        assert!(r.snapshots.is_empty());
    }

    #[tokio::test]
    async fn upstream_failure_without_cache_is_none() {
        let dir = tmpdir("nocache");
        let h = http(BH, 500, "");
        assert!(
            resolve(&h, &dir, Clock::system(), Metric::BlockHeight)
                .await
                .value
                .is_none()
        );
    }

    #[tokio::test]
    async fn malformed_payload_with_unparseable_stale_is_none() {
        let dir = tmpdir("badstale");
        write(
            &dir,
            "block_height_cache.json",
            &json!({"height": 7, "cached_at": "garbage"}),
        );
        let h = http(BH, 200, "<html>");
        assert!(
            resolve(&h, &dir, Clock::system(), Metric::BlockHeight)
                .await
                .value
                .is_none()
        );
    }

    #[tokio::test]
    async fn btc_supply_path_never_serves_stale() {
        let dir = tmpdir("supply");
        let old = utcnow() - chrono::Duration::hours(3);
        write(
            &dir,
            "block_height_cache.json",
            &json!({"height": 7, "cached_at": isoformat(&old)}),
        );
        let h = http(BH, 500, "");
        let r = resolve_block_height_no_stale(&h, &dir, Clock::system()).await;
        assert!(r.value.is_none());
        assert_eq!(
            h.seen.lock().unwrap().len(),
            1,
            "single attempt, like Python"
        );
    }

    #[tokio::test]
    async fn live_fetch_returns_snapshots_for_recorded_metrics() {
        let dir = tmpdir("snap");
        let url = "https://api.alternative.me/fng/";
        let h = http(
            url,
            200,
            r#"{"data":[{"value":"25","value_classification":"Fear","timestamp":"1"}]}"#,
        );
        let r = resolve(&h, &dir, Clock::system(), Metric::FearGreed).await;
        assert_eq!(r.snapshots, vec![("fear_greed", 25.0)]);
    }

    #[test]
    fn rsi_matches_known_value_and_flat_series() {
        assert_eq!(calculate_rsi(&[1.0; 20], 14), Some(100.0));
        assert_eq!(calculate_rsi(&[1.0; 5], 14), None);
        let up: Vec<f64> = (0..20).map(f64::from).collect();
        assert_eq!(calculate_rsi(&up, 14), Some(100.0));
    }

    #[test]
    fn ttls_match_python_constants() {
        assert_eq!(Metric::FearGreed.ttl_secs(), 3600);
        assert_eq!(Metric::BlockHeight.ttl_secs(), 600);
        assert_eq!(Metric::UsDebt.ttl_secs(), 86_400);
        assert_eq!(Metric::BtcRsi.ttl_secs(), 900);
    }
}
