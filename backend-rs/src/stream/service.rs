//! The Rust market-stream service (decision D), shadow stage: follows the
//! series the trader publishes at `zenith:market-stream:requirements`,
//! ingests Coinbase Advanced Trade frames over sharded websockets, builds and
//! rolls up candles with the golden-pinned pipeline, and checkpoints them to
//! its own Valkey namespace for comparison with Python's histories.
//!
//! Closed one-minute candles are finalized against Coinbase's public REST
//! candles after the publication grace (the CanonicalCloseFinalizer), as
//! Python does, so the shadow histories are comparable with Python's.
//!
//! Safety: the shadow namespace is the default; writing Python's namespace
//! requires an explicit opt-in that nothing sets during the shadow stage.
//! The service reads only public market data and never trades.

use std::collections::{BTreeMap, HashMap, HashSet, VecDeque};
use std::sync::Arc;
use std::time::Duration;

use chrono::{DateTime, Utc};
use futures_util::{SinkExt, StreamExt};
use redis::aio::MultiplexedConnection;
use serde_json::{Value, json};
use tokio::sync::mpsc;
use tokio_tungstenite::tungstenite::Message;

use super::backfill::{
    BoundedCandleBackfill, FetchError, Fetcher, Owner, Permit, RateLimitObserver,
    RequirementBackfillResult, Window,
};
use super::checkpoint::{
    CandleCheckpointStore, DEFAULT_MAX_FULL_SEND_BYTES_PER_FLUSH, FlushMode, Namespace,
};
use super::close_feed::{CloseFeed, FeedKind, repair_amends};
use super::close_finalizer::{
    CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS, CanonicalCloseFinalization, CanonicalCloseFinalizer,
    FinalizerTelemetry,
};
use super::connection::{
    ProductSubscriptionPlan, build_product_subscription_plan, build_subscription_messages,
    channels_for_source, shard_logical_products,
};
use super::models::{ClosedCandle, ts};
use super::pipeline::{Requirements, StreamCandlePipeline};
use super::protocol::{Parsed, parse_message};
use super::repair_runner::{
    RepairJob, RepairState, RepairTickInputs, RestProfile, apply_repair_failure,
    apply_repair_result, apply_startup_repair_result, build_repair_job, build_startup_repair_job,
    plan_repair_tick, resolve_rest_profile,
};
use super::rest_budget::{SharedBudget, StreamRestRequestBudget, stream_budget_config};
use super::source_guard::{GuardAction, SourceGuard};
use super::timeframes::seconds;
use crate::pyfmt::py_floordiv;

pub const REQUIREMENTS_KEY: &str = "zenith:market-stream:requirements";
pub const SHADOW_HEALTH_KEY: &str = "zenith:market-stream-rs:health";
pub const COINBASE_WS_URL: &str = "wss://advanced-trade-ws.coinbase.com";
pub const COINBASE_API_URL: &str = "https://api.coinbase.com";
/// supervisor.CANONICAL_RAW_CLOSE_SETTLE_SECONDS
pub const CLOSE_SETTLE_SECONDS: f64 = 3.5;
/// Maximum series checkpointed in one flush tick, so a huge dirty set still
/// fits the flush deadline; the remainder stays dirty for the next tick.
const MAX_CHECKPOINT_SERIES_PER_TICK: usize = 250;
/// Recent per-EVAL microsecond samples kept for the health p95.
const CHECKPOINT_EVAL_RING: usize = 256;
/// One flush tick's shared checkpoint deadline.
const CHECKPOINT_FLUSH_TIMEOUT: Duration = Duration::from_secs(5);
/// The release tag baked in by ship-rust.sh (`ZENITH_RELEASE`), else the crate version.
pub const RELEASE: &str = match option_env!("ZENITH_RELEASE") {
    Some(tag) => tag,
    None => env!("CARGO_PKG_VERSION"),
};

/// Market-time source. Production uses the wall clock; tests inject an
/// accelerated one so minutes close in seconds.
#[derive(Clone)]
pub struct Clock(pub Arc<dyn Fn() -> DateTime<Utc> + Send + Sync>);

impl Clock {
    pub fn now(&self) -> DateTime<Utc> {
        (self.0)()
    }
}

impl Default for Clock {
    fn default() -> Self {
        Self(Arc::new(Utc::now))
    }
}

impl std::fmt::Debug for Clock {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Clock")
    }
}

#[derive(Debug, Clone)]
pub struct StreamConfig {
    pub clock: Clock,
    pub redis_url: String,
    pub ws_url: String,
    pub api_url: String,
    pub namespace: Namespace,
    pub health_key: String,
    pub shards: usize,
    pub subscribe_chunk_size: usize,
    pub subscribe_delay: Duration,
    pub allowed_lateness_seconds: f64,
    pub reconnect_max: Duration,
    /// A socket silent this long is treated as dead (heartbeats arrive every second).
    pub stale_after: Duration,
    pub requirements_poll: Duration,
    pub health_interval: Duration,
    pub checkpoint_interval: Duration,
    pub checkpoint_ttl_seconds: i64,
    /// Kill-switch for the incremental checkpoint wire shape: `1` forces the
    /// legacy full-window EVAL on the live path (rollback without a binary
    /// change). Repair/resume always use full-send explicitly.
    pub checkpoint_full_send: bool,
    /// Per-flush ceiling on legacy full-window EVAL wire bytes
    /// (T-shadow-lua-hotpath throttle): over-budget full-sends wait for the
    /// next flush instead of hogging valkey. Latest-only EVALs always flow.
    pub checkpoint_max_full_send_bytes: u64,
    /// Public REST capacity shared by the stream's owners (0 disables
    /// canonical finalization AND candle-history repair: rollback switch).
    pub rest_requests_per_minute: i64,
    /// Opt-in aggregate REST gate shared with Python through Redis.
    pub shared_rest_budget_enabled: bool,
    /// Twin of Python's STREAM_NATIVE_CANONICAL: take slow-timeframe
    /// canonical candles from Coinbase's native candles instead of 1m rollups.
    pub native_canonical_enabled: bool,
    pub finalize_interval: Duration,
    /// market_stream.config.StreamMarketDataConfig.repair_interval_seconds.
    pub repair_interval: Duration,
    /// market_stream.config.resolve_stream_rest_profile.
    pub rest_profile: RestProfile,
    /// `ZENITH_STREAM_CLOSE_FEED=0` disables the close feed (default on).
    pub close_feed: bool,
}

impl StreamConfig {
    /// Defaults mirror StreamMarketDataConfig; `ZENITH_STREAM_*` overrides.
    pub fn from_env(
        redis_url: String,
        env: impl Fn(&str) -> Option<String>,
    ) -> anyhow::Result<Self> {
        let num = |k: &str, d: f64| -> anyhow::Result<f64> {
            match env(k) {
                None => Ok(d),
                Some(v) => v
                    .parse::<f64>()
                    .map_err(|_| anyhow::anyhow!("{k} must be a number")),
            }
        };
        let namespace = match env("ZENITH_STREAM_NAMESPACE")
            .as_deref()
            .unwrap_or("shadow")
        {
            "shadow" => Namespace::shadow(),
            "primary" if env("ZENITH_STREAM_ALLOW_PRIMARY").as_deref() == Some("1") => {
                Namespace::python()
            }
            "primary" => anyhow::bail!(
                "primary namespace requires ZENITH_STREAM_ALLOW_PRIMARY=1 (cutover only)"
            ),
            other => anyhow::bail!("unknown ZENITH_STREAM_NAMESPACE {other:?}"),
        };
        let shards = num("ZENITH_STREAM_SHARDS", 12.0)?;
        if !(1.0..=32.0).contains(&shards) {
            anyhow::bail!("ZENITH_STREAM_SHARDS must be 1..=32");
        }
        let config = Self {
            clock: Clock::default(),
            redis_url,
            ws_url: env("ZENITH_STREAM_WS_URL").unwrap_or_else(|| COINBASE_WS_URL.into()),
            api_url: env("ZENITH_STREAM_API_URL").unwrap_or_else(|| COINBASE_API_URL.into()),
            namespace,
            health_key: SHADOW_HEALTH_KEY.into(),
            shards: shards as usize,
            subscribe_chunk_size: num("ZENITH_STREAM_SUBSCRIBE_CHUNK_SIZE", 50.0)? as usize,
            subscribe_delay: Duration::from_secs_f64(num(
                "ZENITH_STREAM_SUBSCRIBE_DELAY_SECONDS",
                0.25,
            )?),
            allowed_lateness_seconds: num("ZENITH_STREAM_ALLOWED_LATENESS_SECONDS", 1.5)?,
            reconnect_max: Duration::from_secs_f64(num(
                "ZENITH_STREAM_RECONNECT_MAX_SECONDS",
                60.0,
            )?),
            stale_after: Duration::from_secs_f64(num("ZENITH_STREAM_STALE_AFTER_SECONDS", 30.0)?),
            requirements_poll: Duration::from_secs_f64(num(
                "ZENITH_STREAM_REQUIREMENTS_POLL_SECONDS",
                60.0,
            )?),
            health_interval: Duration::from_secs_f64(num("ZENITH_STREAM_HEALTH_SECONDS", 5.0)?),
            checkpoint_interval: Duration::from_secs_f64(num(
                "ZENITH_STREAM_CHECKPOINT_SECONDS",
                1.0,
            )?),
            checkpoint_ttl_seconds: 86_400,
            checkpoint_full_send: env("ZENITH_STREAM_CHECKPOINT_FULL_SEND").as_deref() == Some("1"),
            checkpoint_max_full_send_bytes: parse_full_send_budget_bytes(num(
                "ZENITH_STREAM_CHECKPOINT_MAX_FULL_SEND_BYTES",
                DEFAULT_MAX_FULL_SEND_BYTES_PER_FLUSH as f64,
            )?)?,
            rest_requests_per_minute: {
                let rpm = num("ZENITH_STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE", 48.0)?;
                if rpm != 0.0 && !(4.0..=360.0).contains(&rpm) {
                    anyhow::bail!(
                        "ZENITH_STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE must be 0 or 4..=360"
                    );
                }
                rpm as i64
            },
            shared_rest_budget_enabled: env_flag(env("ZENITH_STREAM_SHARED_REST_BUDGET_ENABLED")),
            native_canonical_enabled: env_flag(env("ZENITH_STREAM_NATIVE_CANONICAL")),
            finalize_interval: Duration::from_secs_f64(num("ZENITH_STREAM_FINALIZE_SECONDS", 1.0)?),
            repair_interval: {
                let secs = num("ZENITH_STREAM_REPAIR_INTERVAL_SECONDS", 60.0)?;
                if !(1.0..=300.0).contains(&secs) {
                    anyhow::bail!("ZENITH_STREAM_REPAIR_INTERVAL_SECONDS must be 1..=300");
                }
                Duration::from_secs_f64(secs)
            },
            close_feed: env("ZENITH_STREAM_CLOSE_FEED").as_deref() != Some("0"),
            rest_profile: resolve_rest_profile(
                env("ZENITH_STREAM_REST_PROFILE")
                    .as_deref()
                    .unwrap_or("conservative"),
            ),
        };
        if config.shared_rest_budget_enabled && config.rest_requests_per_minute == 0 {
            anyhow::bail!(
                "shared REST budgeting requires ZENITH_STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE > 0"
            );
        }
        Ok(config)
    }
}

/// The trader's published requirements document (requirements_publication.py).
#[derive(Debug, Clone, PartialEq)]
pub struct RequirementsDoc {
    pub version: String,
    pub requirements: Requirements,
}

pub fn parse_requirements(raw: &str) -> Result<RequirementsDoc, String> {
    let doc: Value = serde_json::from_str(raw).map_err(|e| e.to_string())?;
    let version = doc["version"]
        .as_str()
        .ok_or("requirements version missing")?
        .to_string();
    let rows = doc["requirements"]
        .as_array()
        .ok_or("requirements list missing")?;
    let mut requirements = Vec::with_capacity(rows.len());
    for row in rows {
        let (Some(p), Some(t), Some(n)) = (row[0].as_str(), row[1].as_str(), row[2].as_i64())
        else {
            return Err(format!("malformed requirement {row}"));
        };
        if seconds(t).is_none() || n <= 0 {
            return Err(format!("invalid requirement {row}"));
        }
        requirements.push(((p.to_string(), t.to_string()), n));
    }
    Ok(RequirementsDoc {
        version,
        requirements,
    })
}

/// Coinbase public product metadata (`/api/v3/brokerage/market/products`).
pub async fn fetch_products(client: &reqwest::Client, api_url: &str) -> anyhow::Result<Vec<Value>> {
    let url = format!(
        "{}/api/v3/brokerage/market/products",
        api_url.trim_end_matches('/')
    );
    let body: Value = client
        .get(url)
        .send()
        .await?
        .error_for_status()?
        .json()
        .await?;
    Ok(body["products"].as_array().cloned().unwrap_or_default())
}

/// One Coinbase public candles page (public_market_data.get_candles_strict).
pub async fn fetch_public_candles(
    client: &reqwest::Client,
    api_url: &str,
    window: Window,
) -> Result<Vec<Value>, FetchError> {
    let (product, start, end, granularity) = window;
    if !super::models::is_valid_product_id(&product) || seconds(&granularity).is_none() {
        return Err(FetchError::Failed(format!(
            "invalid candles window {product}/{granularity}"
        )));
    }
    // Validated product ids ([A-Z0-9-]) and timeframe names need no escaping.
    let url = format!(
        "{}/api/v3/brokerage/market/products/{product}/candles?start={start}&end={end}&granularity={granularity}",
        api_url.trim_end_matches('/')
    );
    let response = client
        .get(url)
        .send()
        .await
        .map_err(|e| FetchError::Failed(e.to_string()))?;
    let status = response.status();
    if status == reqwest::StatusCode::TOO_MANY_REQUESTS {
        return Err(FetchError::RateLimited);
    }
    if !status.is_success() {
        return Err(FetchError::Failed(format!(
            "public candles {status} for {product}/{granularity}"
        )));
    }
    let body: Value = response
        .json()
        .await
        .map_err(|e| FetchError::Failed(e.to_string()))?;
    body["candles"].as_array().cloned().ok_or_else(|| {
        FetchError::Failed(format!(
            "Public candles response for {product}/{granularity} did not contain a candles list"
        ))
    })
}

pub fn http_client() -> anyhow::Result<reqwest::Client> {
    let mut roots = rustls::RootCertStore::empty();
    roots.extend(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());
    let tls = rustls::ClientConfig::builder_with_provider(Arc::new(
        rustls::crypto::ring::default_provider(),
    ))
    .with_safe_default_protocol_versions()?
    .with_root_certificates(roots)
    .with_no_client_auth();
    Ok(reqwest::Client::builder()
        .use_preconfigured_tls(tls)
        .timeout(Duration::from_secs(30))
        .build()?)
}

/// Requirements restricted to products Coinbase can stream right now.
pub fn streamable(doc: &RequirementsDoc, plan: &ProductSubscriptionPlan) -> Requirements {
    let known: HashSet<&String> = plan.logical_products.iter().collect();
    doc.requirements
        .iter()
        .filter(|((p, _), _)| known.contains(p))
        .cloned()
        .collect()
}

type SourceKey = (i64, i64);

enum Event {
    Connected(SourceKey, Arc<Vec<String>>),
    Disconnected(SourceKey),
    Frame {
        key: SourceKey,
        parsed: Box<Parsed>,
        received_at: DateTime<Utc>,
        products: Arc<Vec<String>>,
    },
    ParseFailure,
    Canonical {
        result: Box<Result<CanonicalCloseFinalization, String>>,
        at: DateTime<Utc>,
        telemetry: FinalizerTelemetry,
        recent_errors: Vec<String>,
        budget: Value,
    },
    Repair {
        job: Box<RepairJob>,
        result: Box<Result<RequirementBackfillResult, String>>,
    },
}

/// Work for the canonical finalizer task, in arrival order.
enum FinalizerCmd {
    Seed(Vec<ClosedCandle>),
    Queue(Vec<ClosedCandle>, DateTime<Utc>),
    Transports(Vec<(String, String)>),
}

/// Work for the repair task, in arrival order. One job is ever in flight:
/// the actor plans and sends the next only after the previous one's
/// `Event::Repair` lands.
enum RepairCmd {
    Job(Box<RepairJob>),
    Transports(Vec<(String, String)>),
}

/// What each finalization pass needs from the pipeline.
#[derive(Clone, Default)]
struct FinalizerInputs {
    one_minute_products: Vec<String>,
    watermarks: HashMap<String, Option<DateTime<Utc>>>,
}

/// The fetcher/permit/rate-limit-observer trio every stream REST owner
/// (canonical finalizer, repair) shares: one HTTP client, one budget.
fn build_rest_hooks(
    cfg: &StreamConfig,
    http: reqwest::Client,
    budget: SharedBudget,
) -> (Fetcher, Permit, RateLimitObserver) {
    let api_url = cfg.api_url.clone();
    let fetcher: Fetcher = Arc::new(move |window: Window| {
        let (http, api_url) = (http.clone(), api_url.clone());
        Box::pin(async move { fetch_public_candles(&http, &api_url, window).await })
    });
    let permit_budget = budget.clone();
    let permit: Permit = Arc::new(move |owner: Owner| {
        let budget = permit_budget.clone();
        Box::pin(async move { budget.reserve(owner.as_str()).await })
    });
    let observer_budget = budget;
    let observer: RateLimitObserver = Arc::new(move || {
        let budget = observer_budget.clone();
        Box::pin(async move { budget.record_rate_limit().await })
    });
    (fetcher, permit, observer)
}

/// Truthy forms accepted by the boolean ZENITH_STREAM_* env vars.
fn env_flag(value: Option<String>) -> bool {
    value
        .as_deref()
        .is_some_and(|value| value == "1" || value.eq_ignore_ascii_case("true"))
}

/// The candle pipeline, with the native-canonical flag taken from config.
fn build_pipeline(cfg: &StreamConfig) -> StreamCandlePipeline {
    let mut pipeline =
        StreamCandlePipeline::new(cfg.allowed_lateness_seconds, CLOSE_SETTLE_SECONDS);
    pipeline.set_native_canonical_enabled(cfg.native_canonical_enabled);
    pipeline
}

/// supervisor.CanonicalCloseFinalizer wiring: public REST candles behind the
/// shared budget, settled after the publication grace.
fn build_finalizer(
    cfg: &StreamConfig,
    http: reqwest::Client,
    budget: SharedBudget,
) -> anyhow::Result<CanonicalCloseFinalizer> {
    let (fetcher, permit, observer) = build_rest_hooks(cfg, http, budget);
    let rpm = cfg.rest_requests_per_minute;
    let backfill = BoundedCandleBackfill::new(fetcher, 1, rpm, None, Owner::Canonical)
        .map_err(anyhow::Error::msg)?
        .with_permit(permit)
        .with_rate_limit_observer(observer);
    let mut finalizer = CanonicalCloseFinalizer::new(
        backfill,
        CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS as f64,
        5.0,
        rpm,
        3,
    )
    .map_err(anyhow::Error::msg)?;
    finalizer.set_native_canonical_enabled(cfg.native_canonical_enabled);
    Ok(finalizer)
}

/// supervisor's `self.backfill` (repair coordinator) wiring: the same shared
/// budget, sized and batched by the configured REST profile
/// (lifecycle.start_market_stream's `repair` BoundedCandleBackfill).
fn build_repair_backfill(
    cfg: &StreamConfig,
    http: reqwest::Client,
    budget: SharedBudget,
) -> anyhow::Result<BoundedCandleBackfill> {
    let (fetcher, permit, observer) = build_rest_hooks(cfg, http, budget);
    let profile = cfg.rest_profile;
    BoundedCandleBackfill::new(
        fetcher,
        profile.repair_max_concurrency,
        cfg.rest_requests_per_minute,
        Some(profile.repair_max_requests_per_batch),
        Owner::Repair,
    )
    .map(|b| b.with_permit(permit).with_rate_limit_observer(observer))
    .map_err(anyhow::Error::msg)
}

/// Runs one repair batch off the actor per job so REST waits never stall
/// frames. One job in flight at a time (the actor plans the next only after
/// this one's result lands).
async fn run_repair_task(
    mut backfill: BoundedCandleBackfill,
    mut commands: mpsc::UnboundedReceiver<RepairCmd>,
    events: mpsc::Sender<Event>,
) {
    while let Some(cmd) = commands.recv().await {
        match cmd {
            RepairCmd::Transports(mapping) => {
                if let Err(e) = backfill.configure_product_transports(&mapping) {
                    tracing::warn!("repair transports update failed: {e}");
                }
            }
            RepairCmd::Job(job) => {
                let gap_windows: HashMap<_, _> = job
                    .gap_windows
                    .iter()
                    .map(|(k, v)| (k.clone(), *v))
                    .collect();
                let result = backfill
                    .backfill_requirements(
                        &job.requirements,
                        job.end,
                        &HashMap::new(),
                        &gap_windows,
                        &job.prior_candles,
                        &job.priority,
                        &job.secondary,
                        None,
                        job.batch_request_limit,
                    )
                    .await;
                if events
                    .send(Event::Repair {
                        job,
                        result: Box::new(result),
                    })
                    .await
                    .is_err()
                {
                    return;
                }
            }
        }
    }
}

/// Runs finalization passes off the actor so REST waits never stall frames.
async fn run_finalizer(
    mut finalizer: CanonicalCloseFinalizer,
    budget: SharedBudget,
    clock: Clock,
    interval: Duration,
    mut commands: mpsc::UnboundedReceiver<FinalizerCmd>,
    inputs: tokio::sync::watch::Receiver<FinalizerInputs>,
    events: mpsc::Sender<Event>,
) {
    let mut tick = tokio::time::interval(interval);
    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let apply = |finalizer: &mut CanonicalCloseFinalizer, cmd: FinalizerCmd| {
        let result = match cmd {
            FinalizerCmd::Seed(candles) => {
                finalizer.seed_canonical_priors(&candles);
                Ok(())
            }
            FinalizerCmd::Queue(candles, at) => finalizer.queue_canonical_closes(&candles, at),
            FinalizerCmd::Transports(mapping) => {
                finalizer.backfill.configure_product_transports(&mapping)
            }
        };
        if let Err(e) = result {
            tracing::warn!("canonical finalizer command failed: {e}");
        }
    };
    loop {
        tokio::select! {
            cmd = commands.recv() => match cmd {
                Some(cmd) => apply(&mut finalizer, cmd),
                None => return,
            },
            _ = tick.tick() => {
                // Everything queued before this pass counts toward it.
                while let Ok(cmd) = commands.try_recv() {
                    apply(&mut finalizer, cmd);
                }
                let now = clock.now();
                let snapshot = inputs.borrow().clone();
                if let Err(e) = finalizer.queue_quiet_closes(
                    &snapshot.one_minute_products,
                    now,
                    &snapshot.watermarks,
                ) {
                    tracing::warn!("canonical quiet-close queue failed: {e}");
                }
                let budget_snapshot = budget.snapshot().await;
                let limit = budget_snapshot["owner_limits"]["canonical"].as_i64();
                let result = finalizer.finalize_ready_candles(now, limit).await;
                let telemetry = finalizer.telemetry(now);
                let recent_errors = finalizer.recent_errors();
                let skip = matches!(&result, Ok(r) if r.finalized.is_empty() && r.skipped.is_empty());
                if !skip {
                    let event = Event::Canonical {
                        result: Box::new(result),
                        at: now,
                        telemetry,
                        recent_errors,
                        budget: budget_snapshot,
                    };
                    if events.send(event).await.is_err() {
                        return;
                    }
                }
            }
        }
    }
}

#[derive(Default)]
struct ShardStats {
    connected: bool,
    products: usize,
    reconnects: u64,
    messages: u64,
}

#[derive(Default)]
struct Stats {
    messages: u64,
    parse_failures: u64,
    trades: u64,
    published: BTreeMap<String, u64>,
    pipeline_errors: u64,
    checkpoint_writes: u64,
    checkpoint_failures: u64,
    checkpoint_incremental: u64,
    checkpoint_fallback: u64,
    checkpoint_forced_heals: u64,
    checkpoint_deferred: u64,
    checkpoint_evals: u64,
    checkpoint_eval_bytes: u64,
    checkpoint_eval_usec: u64,
    checkpoint_eval_max_usec: u64,
    checkpoint_eval_usecs: VecDeque<u64>,
    checkpoint_fallback_eval_usecs: VecDeque<u64>,
    checkpoint_incremental_eval_usecs: VecDeque<u64>,
    restored_series: usize,
    dropped_after_gap: u64,
    /// Coverage-guard actions applied, by kind.
    guard_actions: BTreeMap<&'static str, u64>,
    shards: BTreeMap<i64, ShardStats>,
    last_error: Option<String>,
}

/// Integer mean of a cumulative counter over its event count; 0 with no events.
fn avg(total: u64, count: u64) -> u64 {
    total.checked_div(count).unwrap_or(0)
}

/// Incremental checkpoint hit rate: accepted incrementals over every
/// incremental-mode series write (accepted + full-send fallbacks); None
/// (JSON null) before any such write.
fn hit_rate(incremental: u64, fallback: u64) -> Option<f64> {
    let total = incremental + fallback;
    (total > 0).then(|| incremental as f64 / total as f64)
}

fn backoff(attempt: u32, max: Duration) -> Duration {
    let base = Duration::from_secs(1u64 << attempt.min(10)).min(max);
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.subsec_nanos())
        .unwrap_or(0);
    let jitter = 0.8 + 0.4 * (nanos as f64 / 1e9);
    base.mul_f64(jitter).min(max)
}

/// One websocket source: connect, subscribe, forward parsed + expanded frames.
async fn run_shard(
    cfg: Arc<StreamConfig>,
    shard_id: i64,
    products: Arc<Vec<String>>,
    plan: Arc<ProductSubscriptionPlan>,
    tx: mpsc::Sender<Event>,
    reconnect: Arc<tokio::sync::Notify>,
) {
    let key = (shard_id, 0);
    let channels = channels_for_source(shard_id, 0).expect("non-negative shard");
    let transports = plan.transport_products(products.iter().map(String::as_str));
    let mut attempt = 0u32;
    loop {
        let result: anyhow::Result<()> = async {
            let messages = build_subscription_messages(
                &transports,
                cfg.subscribe_chunk_size,
                &channels,
                true,
                None,
            )
            .map_err(anyhow::Error::msg)?;
            let (mut ws, _) = tokio::time::timeout(
                Duration::from_secs(15),
                tokio_tungstenite::connect_async(cfg.ws_url.as_str()),
            )
            .await??;
            tx.send(Event::Connected(key, products.clone())).await?;
            for (i, m) in messages.iter().enumerate() {
                ws.send(Message::text(m.clone())).await?;
                if i + 1 < messages.len() {
                    tokio::time::sleep(cfg.subscribe_delay).await;
                }
            }
            loop {
                let next = tokio::select! {
                    // The actor saw a sequence gap on this socket: drop it.
                    _ = reconnect.notified() => anyhow::bail!("sequence gap"),
                    next = tokio::time::timeout(cfg.stale_after, ws.next()) => next,
                };
                let Some(frame) =
                    next.map_err(|_| anyhow::anyhow!("no frames for {:?}", cfg.stale_after))?
                else {
                    anyhow::bail!("socket closed");
                };
                let text = match frame? {
                    Message::Text(t) => t,
                    Message::Close(_) => anyhow::bail!("socket closed by peer"),
                    _ => continue,
                };
                let received_at = cfg.clock.now();
                match parse_message(&text) {
                    Ok(parsed) => {
                        if !parsed.unknown {
                            attempt = 0;
                        }
                        let parsed = plan.expand_message(&parsed, Some(&products));
                        tx.send(Event::Frame {
                            key,
                            parsed: Box::new(parsed),
                            received_at,
                            products: products.clone(),
                        })
                        .await?;
                    }
                    Err(_) => tx.send(Event::ParseFailure).await?,
                }
            }
        }
        .await;
        if let Err(e) = result {
            tracing::warn!("stream shard {shard_id} disconnected: {e}");
        }
        if tx.send(Event::Disconnected(key)).await.is_err() {
            return; // actor gone: shutting down
        }
        tokio::time::sleep(backoff(attempt, cfg.reconnect_max)).await;
        attempt = (attempt + 1).min(10);
    }
}

struct Actor {
    cfg: Arc<StreamConfig>,
    pipeline: StreamCandlePipeline,
    checkpoints: CandleCheckpointStore<MultiplexedConnection>,
    redis: MultiplexedConnection,
    dirty: HashSet<(String, String)>,
    /// Ordered close/amend feed (close_feed.rs), flushed on the checkpoint tick.
    feed: CloseFeed,
    /// Series whose history was committed by the latest checkpoint flush; the
    /// feed releases only entries whose history is already written.
    history_committed: HashSet<(String, String)>,
    stats: Stats,
    started_at: DateTime<Utc>,
    requirements_version: Option<String>,
    guard: SourceGuard,
    /// Per-source signal to drop the socket after a sequence gap.
    reconnect: HashMap<SourceKey, Arc<tokio::sync::Notify>>,
    /// Sources whose queued frames are discarded until they reconnect.
    awaiting_reconnect: HashSet<SourceKey>,
    finalizer: Option<mpsc::UnboundedSender<FinalizerCmd>>,
    finalizer_inputs: Option<tokio::sync::watch::Sender<FinalizerInputs>>,
    canonical: CanonicalStats,
    repair_cmd: Option<mpsc::UnboundedSender<RepairCmd>>,
    repair_budget: Option<SharedBudget>,
    repair_state: RepairState,
    repair_in_flight: bool,
    /// `result.completed and result.deferred`: the next repair tick should
    /// run sooner (repair_coordination._repair_candles' 1s re-run).
    repair_progress_pending: bool,
    /// Distinct final transports among required products (rebalance_rest_budget's
    /// `canonical_product_count`), kept current by `configure`.
    canonical_product_count: i64,
}

#[derive(Default)]
struct CanonicalStats {
    passes: u64,
    finalized: u64,
    published: u64,
    errors: u64,
    telemetry: Option<FinalizerTelemetry>,
    recent_errors: Vec<String>,
    budget: Value,
}

impl Actor {
    fn apply(&mut self, actions: Vec<GuardAction>, at: DateTime<Utc>) {
        for action in actions {
            let kind = match &action {
                GuardAction::BeginObservation {
                    planned_restart: true,
                    ..
                } => "begin_observation_planned",
                GuardAction::BeginObservation { .. } => "begin_observation",
                GuardAction::QuarantineBuckets { restart: true, .. } => {
                    "quarantine_buckets_startup"
                }
                GuardAction::QuarantineBuckets { .. } => "quarantine_buckets_snapshot",
                GuardAction::QuarantineProducts {
                    reconnect_recovery: true,
                    ..
                } => "quarantine_products_disconnect",
                GuardAction::QuarantineProducts { .. } => "quarantine_products_sequence_gap",
            };
            *self.stats.guard_actions.entry(kind).or_insert(0) += 1;
            let result = match action {
                GuardAction::BeginObservation {
                    products,
                    restart,
                    planned_restart,
                } => self
                    .pipeline
                    .begin_observation(&products, at, restart, planned_restart),
                GuardAction::QuarantineBuckets { buckets, restart } => self
                    .pipeline
                    .quarantine_buckets(&buckets, restart)
                    .map(|_| ()),
                GuardAction::QuarantineProducts {
                    products,
                    reconnect_recovery,
                } => self
                    .pipeline
                    .quarantine_products(&products, at, reconnect_recovery)
                    .map(|_| ()),
            };
            if let Err(e) = result {
                self.stats.pipeline_errors += 1;
                self.stats.last_error = Some(e.to_string());
            }
        }
    }

    fn handle(&mut self, event: Event) {
        match event {
            Event::Connected(key, products) => {
                // _run_shard order: close source active, then first observation.
                let _ = self.pipeline.set_close_source_active(key, true);
                self.awaiting_reconnect.remove(&key);
                let actions = self.guard.connected(key, &products);
                self.apply(actions, self.cfg.clock.now());
                let s = self.stats.shards.entry(key.0).or_default();
                s.connected = true;
                s.products = products.len();
            }
            Event::Disconnected(key) => {
                let _ = self.pipeline.set_close_source_active(key, false);
                let actions = self.guard.disconnected(key);
                self.apply(actions, self.cfg.clock.now());
                let s = self.stats.shards.entry(key.0).or_default();
                if s.connected {
                    s.reconnects += 1;
                }
                s.connected = false;
            }
            Event::ParseFailure => self.stats.parse_failures += 1,
            Event::Frame {
                key,
                parsed,
                received_at,
                products,
            } => {
                if self.awaiting_reconnect.contains(&key) {
                    self.stats.dropped_after_gap += 1;
                    return;
                }
                self.stats.messages += 1;
                self.stats.trades += parsed.trades.len() as u64;
                self.stats.shards.entry(key.0).or_default().messages += 1;
                let (actions, gap) = self.guard.message(key, &parsed, &received_at);
                self.apply(actions, received_at);
                if gap {
                    // health.record_message found a sequence gap: Python raises
                    // before the frame's trades reach the pipeline.
                    self.awaiting_reconnect.insert(key);
                    if let Some(n) = self.reconnect.get(&key) {
                        n.notify_one();
                    }
                    return;
                }
                match self.pipeline.process_trades(
                    &parsed.trades,
                    received_at,
                    Some(parsed.published_at),
                    Some(key),
                    &products,
                    parsed.heartbeat,
                ) {
                    Ok(published) => {
                        self.record_published(&published, FeedKind::Close);
                        self.queue_canonical(&published, received_at);
                    }
                    Err(e) => {
                        self.stats.pipeline_errors += 1;
                        self.stats.last_error = Some(e.to_string());
                    }
                }
            }
            Event::Canonical {
                result,
                at,
                telemetry,
                recent_errors,
                budget,
            } => {
                self.canonical.passes += 1;
                self.canonical.telemetry = Some(telemetry);
                self.canonical.recent_errors = recent_errors;
                self.canonical.budget = budget;
                match *result {
                    Ok(result) => self.apply_canonical(&result.finalized, at),
                    Err(e) => {
                        self.canonical.errors += 1;
                        self.stats.last_error = Some(format!("canonical finalization: {e}"));
                    }
                }
            }
            Event::Repair { job, result } => {
                self.repair_in_flight = false;
                let interval = self.cfg.repair_interval.as_secs() as i64;
                if job.is_startup {
                    // supervisor.start's one-shot startup repair: no
                    // quiet-key/live-gap/telemetry bookkeeping, matching Python.
                    match *result {
                        Ok(result) => {
                            let before = self.snapshot_series(result.completed.keys());
                            let applied = apply_startup_repair_result(
                                &mut self.pipeline,
                                &mut self.repair_state,
                                &job,
                                &result,
                                interval,
                            );
                            self.feed_repair_amends(&before);
                            if let Err(e) = applied {
                                self.stats.pipeline_errors += 1;
                                self.stats.last_error = Some(format!("startup repair apply: {e}"));
                            }
                        }
                        Err(e) => self.stats.last_error = Some(format!("startup repair: {e}")),
                    }
                    return;
                }
                match *result {
                    Ok(result) => {
                        let before = self.snapshot_series(result.completed.keys());
                        let applied = apply_repair_result(
                            &mut self.pipeline,
                            &mut self.repair_state,
                            &job,
                            &result,
                            interval,
                        );
                        self.feed_repair_amends(&before);
                        match applied {
                            Ok(progress_pending) => self.repair_progress_pending = progress_pending,
                            Err(e) => {
                                self.repair_progress_pending = false;
                                self.stats.pipeline_errors += 1;
                                self.stats.last_error = Some(format!("repair apply: {e}"));
                            }
                        }
                    }
                    Err(e) => {
                        self.repair_progress_pending = false;
                        apply_repair_failure(&mut self.repair_state, &job, interval, &e);
                        self.stats.last_error = Some(format!("repair iteration: {e}"));
                    }
                }
            }
        }
    }

    /// Stored histories of the series a repair is about to rewrite.
    fn snapshot_series<'a>(
        &self,
        keys: impl Iterator<Item = &'a (String, String)>,
    ) -> HashMap<(String, String), Vec<ClosedCandle>> {
        if !self.feed.enabled() {
            return HashMap::new();
        }
        keys.map(|(p, t)| {
            (
                (p.clone(), t.clone()),
                self.pipeline.store.history(p, t).to_vec(),
            )
        })
        .collect()
    }

    /// Repair rewrote stored candles: feed every start that is new (a filled
    /// hole) or changed as an amend, oldest first (the consumer upserts).
    fn feed_repair_amends(&mut self, before: &HashMap<(String, String), Vec<ClosedCandle>>) {
        let mut keys: Vec<&(String, String)> = before.keys().collect();
        keys.sort();
        for key in keys {
            let after = self.pipeline.store.history(&key.0, &key.1);
            let changed = repair_amends(&before[key], after);
            if changed.is_empty() {
                continue;
            }
            self.feed.push_all(FeedKind::Amend, &changed);
            self.history_committed.remove(key);
            self.dirty.insert(key.clone());
        }
    }

    /// Live one-minute closes wait for their canonical REST reference.
    fn queue_canonical(&self, published: &[ClosedCandle], at: DateTime<Utc>) {
        let closes: Vec<ClosedCandle> = published
            .iter()
            .filter(|c| c.timeframe == "ONE_MINUTE")
            .cloned()
            .collect();
        if let (Some(tx), false) = (&self.finalizer, closes.is_empty()) {
            let _ = tx.send(FinalizerCmd::Queue(closes, at));
        }
    }

    /// supervisor.finalize_canonical_closes: replace provisional minutes
    /// with REST's canonical values and republish canonical rollups.
    fn apply_canonical(&mut self, finalized: &[ClosedCandle], at: DateTime<Utc>) {
        if finalized.is_empty() {
            return;
        }
        let mut completed: BTreeMap<(String, String), Vec<ClosedCandle>> = BTreeMap::new();
        for c in finalized {
            completed
                .entry((c.product_id.clone(), c.timeframe.clone()))
                .or_default()
                .push(c.clone());
        }
        match self.pipeline.apply_canonical_backfill(&completed, at) {
            Ok(published) => {
                // Canonical values can rewrite candles deeper than the
                // incremental token suffix: full-send those series once.
                for series in completed.keys() {
                    self.checkpoints.request_full_send(series.clone());
                }
                self.canonical.finalized += finalized.len() as u64;
                self.canonical.published += published.len() as u64;
                self.record_published(&published, FeedKind::Amend);
            }
            Err(e) => {
                self.canonical.errors += 1;
                self.stats.pipeline_errors += 1;
                self.stats.last_error = Some(format!("canonical apply: {e}"));
            }
        }
    }

    /// Publish what the next finalization pass needs (minute series + watermarks).
    fn update_finalizer_inputs(&self) {
        if let Some(tx) = &self.finalizer_inputs {
            let mut products: Vec<String> = self
                .pipeline
                .requirements()
                .keys()
                .filter(|(_, tf)| tf == "ONE_MINUTE")
                .map(|(p, _)| p.clone())
                .collect();
            products.sort();
            tx.send_replace(FinalizerInputs {
                one_minute_products: products,
                watermarks: self.pipeline.get_close_watermarks(),
            });
        }
    }

    /// Load this service's own persisted histories and restore them.
    async fn restore(&mut self, products: &[String]) {
        let mut loaded = HashMap::new();
        for (p, t) in self.pipeline.restore_keys(products) {
            let checkpoint = match self.checkpoints.load_checkpoint(&p, &t).await {
                Ok(c) => c,
                Err(_) => {
                    self.pipeline.restore_failures += 1;
                    None
                }
            };
            let capacity = self.pipeline.store.capacity(&p, &t) as usize;
            let history = match self.checkpoints.load_history(&p, &t, capacity).await {
                Ok(h) => h,
                Err(_) => {
                    self.pipeline.restore_failures += 1;
                    Vec::new()
                }
            };
            if checkpoint.is_some() || !history.is_empty() {
                loaded.insert((p, t), (checkpoint, history));
            }
        }
        match self
            .pipeline
            .restore(products, self.cfg.clock.now(), &loaded)
        {
            Ok(n) => self.stats.restored_series = n,
            Err(e) => self.stats.last_error = Some(e.to_string()),
        }
        // Correction 3: no full-sends on the restore path — the restored
        // window IS the stored window, so just hash it and SET the side key.
        // Anything unprimed (or later diverged) heals through the normal -1
        // path on its first tick, fail-safe.
        let keys: Vec<(String, String)> = loaded.keys().cloned().collect();
        let primed = self.checkpoints.prime_side_keys(&keys).await;
        tracing::info!(
            "stream: primed {} of {} restored side keys",
            primed,
            keys.len()
        );
        tracing::info!(
            "stream: restored {} series from checkpoints",
            self.stats.restored_series
        );
    }

    fn record_published(&mut self, published: &[ClosedCandle], kind: FeedKind) {
        self.feed.push_all(kind, published);
        for c in published {
            *self.stats.published.entry(c.timeframe.clone()).or_insert(0) += 1;
            let key = (c.product_id.clone(), c.timeframe.clone());
            // A new feed entry makes the series' history stale until re-committed.
            self.history_committed.remove(&key);
            self.dirty.insert(key);
        }
    }

    fn configure(
        &mut self,
        requirements: &Requirements,
        plan: &ProductSubscriptionPlan,
    ) -> anyhow::Result<()> {
        let effective = self.pipeline.configure_requirements(requirements)?;
        let wanted: HashSet<&String> = effective.keys().map(|(p, _)| p).collect();
        let mapping: Vec<(String, String)> = plan
            .logical_to_transport
            .iter()
            .filter(|(l, _)| wanted.contains(l))
            .cloned()
            .collect();
        self.pipeline.configure_product_transports(&mapping)?;
        // rebalance_rest_budget's canonical_product_count: distinct final
        // transports among the required products.
        let transports: HashSet<&String> = mapping.iter().map(|(_, t)| t).collect();
        self.canonical_product_count = transports.len() as i64;
        let keep: HashSet<(String, String)> = effective.keys().cloned().collect();
        self.repair_state.retain_series(&keep);
        let caps: Vec<((String, String), usize)> = effective
            .keys()
            .map(|(p, t)| {
                (
                    (p.clone(), t.clone()),
                    self.pipeline.store.capacity(p, t) as usize,
                )
            })
            .collect();
        self.checkpoints.set_history_capacities(&caps)?;
        Ok(())
    }

    /// Append queued close-feed entries (one pipeline, bounded by a timeout so a
    /// stalled Redis cannot wedge the actor). Failures are counted, never fatal.
    async fn flush_close_feed(&mut self) {
        let mut conn = self.redis.clone();
        let before = self.feed.pending_len() as u64;
        if tokio::time::timeout(
            CHECKPOINT_FLUSH_TIMEOUT,
            self.feed.flush_ready(&mut conn, &self.history_committed),
        )
        .await
        .is_err()
        {
            self.feed.failures += before;
        }
    }

    /// Checkpoint every touched series: newest stored candle + bounded history.
    ///
    /// Fault-isolated per series: one poisoned series fails alone, healthy
    /// series persist, and only the series that actually failed are re-dirtied
    /// for the next tick — never the whole tick.
    async fn flush_checkpoints(&mut self) {
        if self.dirty.is_empty() {
            return;
        }
        // Bound one flush so a huge dirty set still fits the deadline; the
        // remainder stays dirty for the next tick.
        let mut series: Vec<(String, String)> = self
            .dirty
            .iter()
            .take(MAX_CHECKPOINT_SERIES_PER_TICK)
            .cloned()
            .collect();
        series.sort();
        for key in &series {
            self.dirty.remove(key);
        }
        let mut latest = Vec::with_capacity(series.len());
        let mut histories: HashMap<_, &[ClosedCandle]> = HashMap::new();
        for (p, t) in series {
            let history = self.pipeline.store.history(&p, &t);
            // No candles yet: nothing to save, stays clean.
            if let Some(last) = history.last() {
                latest.push(last.clone());
                // Latest-excluded contract: the checkpoint caller proves the
                // pre-image window against the stored state, with the
                // incoming latest travelling separately. Passing the full
                // window (latest included) is fail-safe but never proves —
                // the shape decision would read the latest as its own tail
                // and every length/hash expectation would miss — so the
                // unflushed latest is always split out here. Flushes with no
                // new close (retries) decline into a full-send heal when the
                // pre-image no longer matches; same end state, just slower.
                let pre_image = &history[..history.len() - 1];
                histories.insert((p, t), pre_image);
            }
        }
        if latest.is_empty() {
            return;
        }
        let mode = if self.cfg.checkpoint_full_send {
            FlushMode::Full
        } else {
            FlushMode::Incremental
        };
        let summary = self
            .checkpoints
            .save_checkpoints_isolated_trusted(
                &latest,
                &histories,
                Some(CHECKPOINT_FLUSH_TIMEOUT),
                mode,
            )
            .await;
        self.history_committed
            .extend(summary.written.iter().cloned());
        self.stats.checkpoint_writes += summary.written.len() as u64;
        self.stats.checkpoint_failures += summary.failed.len() as u64;
        self.stats.checkpoint_incremental += summary.incremental as u64;
        self.stats.checkpoint_fallback += summary.fallback as u64;
        self.stats.checkpoint_forced_heals += summary.forced_heals as u64;
        self.stats.checkpoint_deferred += summary.deferred.len() as u64;
        self.stats.checkpoint_evals += summary.evals as u64;
        self.stats.checkpoint_eval_bytes += summary.eval_bytes;
        self.stats.checkpoint_eval_usec += summary.eval_usecs.iter().sum::<u64>();
        for usec in summary.eval_usecs {
            self.stats.checkpoint_eval_max_usec = self.stats.checkpoint_eval_max_usec.max(usec);
            if self.stats.checkpoint_eval_usecs.len() == CHECKPOINT_EVAL_RING {
                self.stats.checkpoint_eval_usecs.pop_front();
            }
            self.stats.checkpoint_eval_usecs.push_back(usec);
        }
        for usec in summary.fallback_eval_usecs {
            if self.stats.checkpoint_fallback_eval_usecs.len() == CHECKPOINT_EVAL_RING {
                self.stats.checkpoint_fallback_eval_usecs.pop_front();
            }
            self.stats.checkpoint_fallback_eval_usecs.push_back(usec);
        }
        for usec in summary.incremental_eval_usecs {
            if self.stats.checkpoint_incremental_eval_usecs.len() == CHECKPOINT_EVAL_RING {
                self.stats.checkpoint_incremental_eval_usecs.pop_front();
            }
            self.stats.checkpoint_incremental_eval_usecs.push_back(usec);
        }
        tracing::debug!(
            "stream: checkpoint flush mode={mode:?} written={} incremental={} fallback={} \
             deferred={} evals={} bytes={} usec_total={}",
            summary.written.len(),
            summary.incremental,
            summary.fallback,
            summary.deferred.len(),
            summary.evals,
            summary.eval_bytes,
            self.stats.checkpoint_eval_usec,
        );
        if let Some((_, reason)) = summary.failed.last() {
            self.stats.last_error = Some(reason.clone());
        }
        // Retry next tick: the store still holds the content, but only for
        // the series that actually failed — plus budget-deferred series,
        // which were never attempted.
        self.dirty
            .extend(summary.failed.into_iter().map(|(s, _)| s));
        self.dirty.extend(summary.deferred);
    }

    /// Nearest-rank p95 over the recent per-EVAL microsecond ring (each
    /// sample is one EVAL's share of its pipeline batch, so this is the p95
    /// of batch-attributed EVAL cost, not of isolated EVALs).
    fn checkpoint_eval_p95(&self) -> u64 {
        Self::eval_p95(&self.stats.checkpoint_eval_usecs)
    }

    fn eval_p95(ring: &VecDeque<u64>) -> u64 {
        let n = ring.len();
        if n == 0 {
            return 0;
        }
        let mut sorted: Vec<u64> = ring.iter().copied().collect();
        sorted.sort_unstable();
        sorted[(n * 95).div_ceil(100).max(1).min(n) - 1]
    }

    fn health_doc(&mut self) -> Value {
        let mut counts: BTreeMap<&'static str, u64> = BTreeMap::new();
        let keys: Vec<(String, String)> = self.pipeline.requirements().keys().cloned().collect();
        for (p, t) in &keys {
            *counts
                .entry(self.pipeline.health(p, t).as_str())
                .or_insert(0) += 1;
        }
        let shards: Vec<Value> = self
            .stats
            .shards
            .iter()
            .map(|(id, s)| {
                json!({"shard": id, "connected": s.connected, "products": s.products,
                       "reconnects": s.reconnects, "messages": s.messages})
            })
            .collect();
        json!({
            "service": "zenith-stream",
            "version": RELEASE,
            "namespace": self.cfg.namespace.checkpoint,
            "started_at": self.started_at.to_rfc3339(),
            "updated_at": Utc::now().to_rfc3339(),
            "requirements_version": self.requirements_version,
            "series": keys.len(),
            "series_health": counts,
            "messages": self.stats.messages,
            "parse_failures": self.stats.parse_failures,
            "trades": self.stats.trades,
            "published": self.stats.published,
            "pipeline_errors": self.stats.pipeline_errors,
            "quarantined_trades": self.pipeline.quarantined_trade_count,
            "checkpoint_writes": self.stats.checkpoint_writes,
            "checkpoint_failures": self.stats.checkpoint_failures,
            "close_feed_appended": self.feed.appended,
            "close_feed_failures": self.feed.failures,
            "close_feed_last_seq": self.feed.last_seq,
            "checkpoint_incremental": self.stats.checkpoint_incremental,
            "checkpoint_fallback": self.stats.checkpoint_fallback,
            "checkpoint_forced_heals": self.stats.checkpoint_forced_heals,
            "checkpoint_deferred": self.stats.checkpoint_deferred,
            "checkpoint_incremental_hit_rate": hit_rate(
                self.stats.checkpoint_incremental,
                self.stats.checkpoint_fallback,
            ),
            "checkpoint_divert_reasons": {
                "no_history_key": self.checkpoints.divert_reasons().no_history_key,
                "short_history": self.checkpoints.divert_reasons().short_history,
                "tail_mismatch": self.checkpoints.divert_reasons().tail_mismatch,
                "no_desc": self.checkpoints.divert_reasons().no_desc,
                "shape_none": self.checkpoints.divert_reasons().shape_none,
                "prior_none": self.checkpoints.divert_reasons().prior_none,
            },
            "checkpoint_evals": self.stats.checkpoint_evals,
            "checkpoint_eval_bytes_avg": avg(self.stats.checkpoint_eval_bytes, self.stats.checkpoint_evals),
            "checkpoint_eval_usec_avg": avg(self.stats.checkpoint_eval_usec, self.stats.checkpoint_evals),
            "checkpoint_eval_usec_p95": self.checkpoint_eval_p95(),
            "checkpoint_fallback_eval_usec_p95": Self::eval_p95(&self.stats.checkpoint_fallback_eval_usecs),
            "checkpoint_incremental_eval_usec_p95": Self::eval_p95(&self.stats.checkpoint_incremental_eval_usecs),
            "checkpoint_eval_max_usec": self.stats.checkpoint_eval_max_usec,
            "restored_series": self.stats.restored_series,
            "restore_failures": self.pipeline.restore_failures,
            "sequence_gaps": self.guard.sequence_gaps,
            "out_of_order_messages": self.guard.out_of_order_messages,
            "dropped_after_gap": self.stats.dropped_after_gap,
            "guard_actions": self.stats.guard_actions,
            "canonical": self.canonical_doc(),
            "repair": self.repair_doc(),
            "last_error": self.stats.last_error,
            "rss_bytes": rss_bytes(),
            "shards": shards,
        })
    }

    fn canonical_doc(&self) -> Value {
        let Some(t) = &self.canonical.telemetry else {
            return json!({"enabled": self.finalizer.is_some(), "passes": self.canonical.passes});
        };
        json!({
            "enabled": self.finalizer.is_some(),
            "passes": self.canonical.passes,
            "finalized": self.canonical.finalized,
            "published": self.canonical.published,
            "errors": self.canonical.errors,
            "pending": t.pending,
            "ready": t.ready,
            "attempted": t.attempted,
            "deferred": t.deferred,
            "capacity_deferred": t.capacity_deferred,
            "rest_errors": t.rest_errors,
            "exact_candle_missing": t.exact_candle_missing,
            "requests": t.requests,
            "recent_errors": self.canonical.recent_errors,
            "budget": self.canonical.budget,
        })
    }

    fn repair_doc(&self) -> Value {
        let mut doc = self.repair_state.snapshot();
        let map = doc.as_object_mut().expect("repair snapshot is an object");
        map.insert("enabled".into(), json!(self.repair_cmd.is_some()));
        map.insert("in_flight".into(), json!(self.repair_in_flight));
        doc
    }

    /// Plan the next repair job from current pipeline/backoff state and,
    /// through the repair channel, run its REST fetch off the actor.
    /// `_repair_candles`'s selection prelude, rebalance and job assembly.
    async fn tick_repair(&mut self) {
        let (Some(cmd_tx), Some(budget)) = (&self.repair_cmd, &self.repair_budget) else {
            return;
        };
        if self.repair_in_flight {
            return;
        }
        let now = self.cfg.clock.now();
        let now_ts = ts(&now);
        let inputs = RepairTickInputs {
            pending_full: self.pipeline.get_repair_requirements(Some(now)),
            gaps: self
                .pipeline
                .get_gap_requirements(false)
                .into_keys()
                .collect(),
            restart_gaps_all: self
                .pipeline
                .get_gap_requirements(true)
                .into_keys()
                .collect(),
        };
        let plan = plan_repair_tick(&inputs, &self.repair_state, now_ts);

        let rebalance_inputs = super::repair_coordination::RebalanceInputs {
            gaps: &inputs.gaps,
            restart_gaps: &inputs.restart_gaps_all,
            stuck_live_gap_keys: &plan.stuck,
            pending: &inputs.pending_full,
            not_before: &self.repair_state.not_before,
            checked_at: now_ts,
            restart_recovery_pending: false,
            recovery_exercise_pending: false,
            canonical_product_count: self.canonical_product_count,
            warmup_boost_enabled: self.cfg.rest_profile.warmup_boost_enabled,
            warmup_canonical_reserve_per_minute: self
                .cfg
                .rest_profile
                .warmup_canonical_reserve_per_minute,
        };
        if let Err(e) = budget.rebalance(&rebalance_inputs).await {
            tracing::warn!("stream repair rebalance failed: {e}");
        }
        let snapshot = budget.snapshot().await;
        let effective = snapshot["effective_max_requests_per_minute"]
            .as_i64()
            .unwrap_or(0);
        let repair_limit = snapshot["owner_limits"]["repair"].as_i64().unwrap_or(0);
        let batch_request_limit = Some(effective.min(repair_limit));

        let repair_end = py_floordiv(now_ts, 60.0) as i64 * 60;
        let Some(job) = build_repair_job(
            &mut self.pipeline,
            plan,
            now,
            repair_end,
            batch_request_limit,
        ) else {
            self.repair_progress_pending = false;
            return;
        };
        self.repair_in_flight = true;
        let _ = cmd_tx.send(RepairCmd::Job(Box::new(job)));
    }

    async fn publish_health(&mut self) {
        let doc = self.health_doc().to_string();
        let ttl = (self.cfg.health_interval.as_secs() * 6).max(30);
        let result: redis::RedisResult<()> = redis::cmd("SET")
            .arg(&self.cfg.health_key)
            .arg(doc)
            .arg("EX")
            .arg(ttl)
            .query_async(&mut self.redis)
            .await;
        if let Err(e) = result {
            tracing::warn!("stream health publish failed: {e}");
        }
    }
}

/// Resident set size (Linux); None elsewhere.
fn rss_bytes() -> Option<u64> {
    let statm = std::fs::read_to_string("/proc/self/statm").ok()?;
    let pages: u64 = statm.split_whitespace().nth(1)?.parse().ok()?;
    Some(pages * 4096)
}

async fn load_requirements(
    redis: &mut MultiplexedConnection,
) -> anyhow::Result<Option<RequirementsDoc>> {
    let raw: Option<String> = redis::cmd("GET")
        .arg(REQUIREMENTS_KEY)
        .query_async(redis)
        .await?;
    raw.map(|r| parse_requirements(&r).map_err(anyhow::Error::msg))
        .transpose()
}

/// Run until `shutdown` resolves. Re-shards when the required product set changes.
pub async fn run(
    cfg: StreamConfig,
    shutdown: impl std::future::Future<Output = ()>,
) -> anyhow::Result<()> {
    let cfg = Arc::new(cfg);
    let client = redis::Client::open(cfg.redis_url.as_str())?;
    let redis = client.get_multiplexed_async_connection().await?;
    let http = http_client()?;
    let started_at = Utc::now();
    let mut actor = Actor {
        cfg: cfg.clone(),
        pipeline: build_pipeline(&cfg),
        checkpoints: {
            let mut store = CandleCheckpointStore::new(
                redis.clone(),
                cfg.checkpoint_ttl_seconds,
                cfg.namespace.clone(),
            )?;
            store.set_max_full_send_bytes_per_flush(cfg.checkpoint_max_full_send_bytes)?;
            store
        },
        redis: redis.clone(),
        dirty: HashSet::new(),
        history_committed: HashSet::new(),
        feed: CloseFeed::new(
            &cfg.namespace,
            started_at.timestamp_millis().to_string(),
            cfg.close_feed,
        ),
        stats: Stats::default(),
        started_at,
        requirements_version: None,
        guard: SourceGuard::default(),
        reconnect: HashMap::new(),
        awaiting_reconnect: HashSet::new(),
        finalizer: None,
        finalizer_inputs: None,
        canonical: CanonicalStats::default(),
        repair_cmd: None,
        repair_budget: None,
        repair_state: RepairState::default(),
        repair_in_flight: false,
        repair_progress_pending: false,
        canonical_product_count: 0,
    };
    // Canonical and repair events outlive re-sharding, so they share one channel.
    let (canonical_tx, mut canonical_rx) = mpsc::channel::<Event>(64);
    let mut repair_task = None;
    let finalizer_task = if cfg.rest_requests_per_minute > 0 {
        let local_budget = StreamRestRequestBudget::new(
            &stream_budget_config(cfg.rest_requests_per_minute).map_err(anyhow::Error::msg)?,
        )
        .map_err(anyhow::Error::msg)?;
        let budget = if cfg.shared_rest_budget_enabled {
            SharedBudget::with_shared_redis(
                local_budget,
                redis.clone(),
                cfg.rest_requests_per_minute,
                60.0 / cfg.rest_requests_per_minute as f64,
                "zenith:market-stream:shared-rest-budget",
            )
            .map_err(anyhow::Error::msg)?
        } else {
            SharedBudget::new(local_budget)
        };
        let finalizer = build_finalizer(&cfg, http.clone(), budget.clone())?;
        let (cmd_tx, cmd_rx) = mpsc::unbounded_channel();
        let (inputs_tx, inputs_rx) = tokio::sync::watch::channel(FinalizerInputs::default());
        actor.finalizer = Some(cmd_tx);
        actor.finalizer_inputs = Some(inputs_tx);
        let finalizer_task = Some(tokio::spawn(run_finalizer(
            finalizer,
            budget.clone(),
            cfg.clock.clone(),
            cfg.finalize_interval,
            cmd_rx,
            inputs_rx,
            canonical_tx.clone(),
        )));
        let repair_backfill = build_repair_backfill(&cfg, http.clone(), budget.clone())?;
        let (repair_cmd_tx, repair_cmd_rx) = mpsc::unbounded_channel();
        actor.repair_cmd = Some(repair_cmd_tx);
        actor.repair_budget = Some(budget);
        repair_task = Some(tokio::spawn(run_repair_task(
            repair_backfill,
            repair_cmd_rx,
            canonical_tx.clone(),
        )));
        drop(canonical_tx);
        finalizer_task
    } else {
        drop(canonical_tx);
        None
    };
    // Ticks the repair loop on its own cadence, resettable to a shorter
    // 1s follow-up when a batch made progress but deferred the rest
    // (repair_coordination._repair_candles).
    let mut repair_next = tokio::time::Instant::now();
    let mut first_start = true;
    tokio::pin!(shutdown);
    let mut poll_redis = redis.clone();
    loop {
        // Wait for the trader's requirements and a product plan.
        let doc = loop {
            match load_requirements(&mut poll_redis).await {
                Ok(Some(doc)) => break doc,
                Ok(None) => tracing::info!("waiting for {REQUIREMENTS_KEY}"),
                Err(e) => tracing::warn!("requirements unreadable: {e}"),
            }
            tokio::select! {
                _ = &mut shutdown => return Ok(()),
                _ = tokio::time::sleep(cfg.requirements_poll.min(Duration::from_secs(10))) => {}
            }
        };
        if cfg.shared_rest_budget_enabled {
            actor
                .repair_budget
                .as_ref()
                .ok_or_else(|| anyhow::anyhow!("shared stream REST budget is unavailable"))?
                .reserve_shared_rest_request()
                .await
                .map_err(anyhow::Error::msg)?;
        }
        let plan = Arc::new(build_product_subscription_plan(
            &fetch_products(&http, &cfg.api_url).await?,
        ));
        let requirements = streamable(&doc, &plan);
        actor.configure(&requirements, &plan)?;
        if let Some(tx) = &actor.finalizer {
            let _ = tx.send(FinalizerCmd::Transports(plan.logical_to_transport.clone()));
        }
        if let Some(tx) = &actor.repair_cmd {
            let _ = tx.send(RepairCmd::Transports(plan.logical_to_transport.clone()));
        }
        actor.requirements_version = Some(doc.version.clone());
        let products: Vec<String> = {
            let set: std::collections::BTreeSet<String> =
                requirements.iter().map(|((p, _), _)| p.clone()).collect();
            set.into_iter().collect()
        };
        if first_start {
            // supervisor.start: reload persisted histories (restart quarantine
            // included), then quarantine each product's first live minute.
            first_start = false;
            actor.restore(&products).await;
            if let Some(tx) = &actor.finalizer {
                let _ = tx.send(FinalizerCmd::Seed(
                    actor.pipeline.latest_one_minute_closes(&products),
                ));
            }
            // supervisor.start's one-shot startup gap repair, run once
            // before sockets connect so restored/registered series don't
            // wait out the periodic loop's throttled cadence.
            if let (Some(cmd_tx), Some(budget)) =
                (actor.repair_cmd.clone(), actor.repair_budget.clone())
            {
                let now = cfg.clock.now();
                let now_ts = ts(&now);
                let pending_full = actor.pipeline.get_repair_requirements(Some(now));
                let gaps: std::collections::BTreeSet<_> = actor
                    .pipeline
                    .get_gap_requirements(false)
                    .into_keys()
                    .collect();
                let restart_gaps_all: std::collections::BTreeSet<_> = actor
                    .pipeline
                    .get_gap_requirements(true)
                    .into_keys()
                    .collect();
                let rebalance_inputs = super::repair_coordination::RebalanceInputs {
                    gaps: &gaps,
                    restart_gaps: &restart_gaps_all,
                    stuck_live_gap_keys: &std::collections::BTreeSet::new(),
                    pending: &pending_full,
                    not_before: &actor.repair_state.not_before,
                    checked_at: now_ts,
                    restart_recovery_pending: false,
                    recovery_exercise_pending: false,
                    canonical_product_count: actor.canonical_product_count,
                    warmup_boost_enabled: cfg.rest_profile.warmup_boost_enabled,
                    warmup_canonical_reserve_per_minute: cfg
                        .rest_profile
                        .warmup_canonical_reserve_per_minute,
                };
                if let Err(e) = budget.rebalance(&rebalance_inputs).await {
                    tracing::warn!("stream startup repair rebalance failed: {e}");
                }
                let repair_end = py_floordiv(now_ts, 60.0) as i64 * 60;
                if let Some(job) = build_startup_repair_job(&mut actor.pipeline, now, repair_end) {
                    actor.repair_in_flight = true;
                    let _ = cmd_tx.send(RepairCmd::Job(Box::new(job)));
                    if let Some(event) = canonical_rx.recv().await {
                        actor.handle(event);
                    }
                }
            }
            actor.guard.startup(&products);
        }
        let shards =
            shard_logical_products(&plan, &products, cfg.shards).map_err(anyhow::Error::msg)?;
        tracing::info!(
            "stream: {} series, {} products, {} shards (requirements {})",
            requirements.len(),
            products.len(),
            shards.len(),
            doc.version
        );
        let (tx, mut rx) = mpsc::channel::<Event>(4096);
        let tasks: Vec<_> = shards
            .into_iter()
            .enumerate()
            .map(|(i, shard)| {
                let signal = Arc::new(tokio::sync::Notify::new());
                actor.reconnect.insert((i as i64, 0), signal.clone());
                tokio::spawn(run_shard(
                    cfg.clone(),
                    i as i64,
                    Arc::new(shard),
                    plan.clone(),
                    tx.clone(),
                    signal,
                ))
            })
            .collect();
        drop(tx);
        let mut checkpoint_tick = tokio::time::interval(cfg.checkpoint_interval);
        let mut health_tick = tokio::time::interval(cfg.health_interval);
        let mut requirements_tick = tokio::time::interval(cfg.requirements_poll);
        requirements_tick.tick().await;
        let reshard = loop {
            tokio::select! {
                _ = &mut shutdown => break false,
                Some(event) = rx.recv() => actor.handle(event),
                Some(event) = canonical_rx.recv() => {
                    let is_repair = matches!(event, Event::Repair { .. });
                    actor.handle(event);
                    if is_repair {
                        let delay = if actor.repair_progress_pending {
                            Duration::from_secs(1)
                        } else {
                            cfg.repair_interval
                        };
                        repair_next = tokio::time::Instant::now() + delay;
                    }
                }
                _ = tokio::time::sleep_until(repair_next), if actor.repair_cmd.is_some() && !actor.repair_in_flight => {
                    actor.tick_repair().await;
                    if !actor.repair_in_flight {
                        repair_next = tokio::time::Instant::now() + cfg.repair_interval;
                    }
                }
                _ = checkpoint_tick.tick() => {
                    actor.update_finalizer_inputs();
                    actor.flush_checkpoints().await;
                    actor.flush_close_feed().await;
                }
                _ = health_tick.tick() => actor.publish_health().await,
                _ = requirements_tick.tick() => {
                    match load_requirements(&mut poll_redis).await {
                        Ok(Some(next)) if next.version != doc.version => {
                            let next_products: std::collections::BTreeSet<String> =
                                streamable(&next, &plan).iter().map(|((p, _), _)| p.clone()).collect();
                            if next_products.iter().eq(products.iter()) {
                                // Same products: reconfigure in place, sockets untouched.
                                if let Err(e) = actor.configure(&streamable(&next, &plan), &plan) {
                                    actor.stats.last_error = Some(e.to_string());
                                } else {
                                    actor.requirements_version = Some(next.version.clone());
                                }
                            } else {
                                break true;
                            }
                        }
                        Ok(_) => {}
                        Err(e) => tracing::warn!("requirements poll failed: {e}"),
                    }
                }
            }
        };
        for t in &tasks {
            t.abort();
        }
        // Aborted sockets never report: run the same disconnect path they
        // would (close source, guard bookkeeping, quarantine what was lost).
        for shard in actor.stats.shards.keys().copied().collect::<Vec<_>>() {
            if actor.stats.shards[&shard].connected {
                actor.handle(Event::Disconnected((shard, 0)));
            }
        }
        actor.awaiting_reconnect.clear();
        actor.flush_checkpoints().await;
        actor.flush_close_feed().await;
        actor.publish_health().await;
        if !reshard {
            if let Some(task) = &finalizer_task {
                task.abort();
            }
            if let Some(task) = &repair_task {
                task.abort();
            }
            return Ok(());
        }
        tracing::info!("stream: required products changed; re-sharding");
    }
}

/// Parse `ZENITH_STREAM_CHECKPOINT_MAX_FULL_SEND_BYTES`: must be a positive
/// integer — fractions are rejected rather than silently truncated.
fn parse_full_send_budget_bytes(v: f64) -> anyhow::Result<u64> {
    if !(1.0..=(u64::MAX as f64)).contains(&v) || v.fract() != 0.0 {
        anyhow::bail!("ZENITH_STREAM_CHECKPOINT_MAX_FULL_SEND_BYTES must be a positive integer");
    }
    Ok(v as u64)
}

#[cfg(test)]
mod full_send_budget_tests {
    use super::{
        SharedBudget, StreamConfig, StreamRestRequestBudget, build_finalizer, build_pipeline,
        http_client, parse_full_send_budget_bytes, stream_budget_config,
    };

    #[tokio::test]
    async fn cooldown_precedes_next_permit() {
        let cfg = StreamConfig::from_env("redis://127.0.0.1:6379/0".into(), |_| None).unwrap();
        let budget = SharedBudget::new(
            StreamRestRequestBudget::new(
                &stream_budget_config(cfg.rest_requests_per_minute).unwrap(),
            )
            .unwrap(),
        );
        let (_, _, observe) = super::build_rest_hooks(&cfg, http_client().unwrap(), budget.clone());
        assert_eq!(budget.snapshot().await["rate_limit_events"], 0);
        observe().await;
        let snapshot = budget.snapshot().await;
        assert_eq!(snapshot["rate_limit_events"], 1);
        assert!(snapshot["cooldown_remaining_seconds"].as_f64().unwrap() > 0.0);
    }

    #[test]
    fn accepts_positive_integers() {
        assert_eq!(parse_full_send_budget_bytes(1.0).unwrap(), 1);
        assert_eq!(
            parse_full_send_budget_bytes(1_048_576.0).unwrap(),
            1_048_576
        );
    }

    #[test]
    fn rejects_zero_negative_and_fractions() {
        for v in [0.0, -3.0, 1_048_576.5, 0.1] {
            assert!(
                parse_full_send_budget_bytes(v).is_err(),
                "{v} must be rejected"
            );
        }
    }

    #[test]
    fn shared_rest_budget_is_default_off_and_requires_explicit_enablement() {
        let disabled = StreamConfig::from_env("redis://127.0.0.1:6379/0".into(), |_| None).unwrap();
        assert!(!disabled.shared_rest_budget_enabled);

        let enabled = StreamConfig::from_env("redis://127.0.0.1:6379/0".into(), |key| {
            (key == "ZENITH_STREAM_SHARED_REST_BUDGET_ENABLED").then(|| "true".to_string())
        })
        .unwrap();
        assert!(enabled.shared_rest_budget_enabled);

        let disabled_capacity =
            StreamConfig::from_env("redis://127.0.0.1:6379/0".into(), |key| match key {
                "ZENITH_STREAM_SHARED_REST_BUDGET_ENABLED" => Some("1".to_string()),
                "ZENITH_STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE" => Some("0".to_string()),
                _ => None,
            });
        assert!(disabled_capacity.is_err());
    }

    #[test]
    fn native_canonical_env_parses_like_other_bool_flags() {
        let parse = |v: Option<&str>| {
            StreamConfig::from_env("redis://127.0.0.1:6379/0".into(), |key| {
                (key == "ZENITH_STREAM_NATIVE_CANONICAL")
                    .then(|| v.map(str::to_string))
                    .flatten()
            })
            .unwrap()
            .native_canonical_enabled
        };
        assert!(!parse(None));
        assert!(parse(Some("1")));
        assert!(parse(Some("TRUE")));
        assert!(!parse(Some("garbage")));
        assert!(!parse(Some("0")));
    }

    #[tokio::test]
    async fn native_canonical_config_reaches_pipeline_and_finalizer() {
        for want in [false, true] {
            let cfg = StreamConfig::from_env("redis://127.0.0.1:6379/0".into(), |key| {
                (key == "ZENITH_STREAM_NATIVE_CANONICAL" && want).then(|| "true".to_string())
            })
            .unwrap();
            assert_eq!(build_pipeline(&cfg).native_canonical_enabled(), want);
            let budget = SharedBudget::new(
                StreamRestRequestBudget::new(
                    &stream_budget_config(cfg.rest_requests_per_minute).unwrap(),
                )
                .unwrap(),
            );
            let finalizer = build_finalizer(&cfg, http_client().unwrap(), budget).unwrap();
            assert_eq!(finalizer.native_canonical_enabled(), want);
        }
    }
}
