//! The Rust market-stream service (decision D), shadow stage: follows the
//! series the trader publishes at `zenith:market-stream:requirements`,
//! ingests Coinbase Advanced Trade frames over sharded websockets, builds and
//! rolls up candles with the golden-pinned pipeline, and checkpoints them to
//! its own Valkey namespace for comparison with Python's histories.
//!
//! Safety: the shadow namespace is the default; writing Python's namespace
//! requires an explicit opt-in that nothing sets during the shadow stage.
//! The service reads only public market data and never trades.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::Arc;
use std::time::Duration;

use chrono::{DateTime, Utc};
use futures_util::{SinkExt, StreamExt};
use redis::aio::MultiplexedConnection;
use serde_json::{Value, json};
use tokio::sync::mpsc;
use tokio_tungstenite::tungstenite::Message;

use super::checkpoint::{CandleCheckpointStore, Namespace};
use super::connection::{
    ProductSubscriptionPlan, build_product_subscription_plan, build_subscription_messages,
    channels_for_source, shard_logical_products,
};
use super::models::ClosedCandle;
use super::pipeline::{Requirements, StreamCandlePipeline};
use super::protocol::{Parsed, parse_message};
use super::timeframes::seconds;

pub const REQUIREMENTS_KEY: &str = "zenith:market-stream:requirements";
pub const SHADOW_HEALTH_KEY: &str = "zenith:market-stream-rs:health";
pub const COINBASE_WS_URL: &str = "wss://advanced-trade-ws.coinbase.com";
pub const COINBASE_API_URL: &str = "https://api.coinbase.com";
/// supervisor.CANONICAL_RAW_CLOSE_SETTLE_SECONDS
pub const CLOSE_SETTLE_SECONDS: f64 = 3.5;

#[derive(Debug, Clone)]
pub struct StreamConfig {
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
        Ok(Self {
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
        })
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
    Connected(SourceKey),
    Disconnected(SourceKey, Arc<Vec<String>>),
    Frame {
        key: SourceKey,
        parsed: Box<Parsed>,
        received_at: DateTime<Utc>,
        products: Arc<Vec<String>>,
    },
    ParseFailure,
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
    shards: BTreeMap<i64, ShardStats>,
    last_error: Option<String>,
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
            tx.send(Event::Connected(key)).await?;
            for (i, m) in messages.iter().enumerate() {
                ws.send(Message::text(m.clone())).await?;
                if i + 1 < messages.len() {
                    tokio::time::sleep(cfg.subscribe_delay).await;
                }
            }
            loop {
                let Some(frame) = tokio::time::timeout(cfg.stale_after, ws.next())
                    .await
                    .map_err(|_| anyhow::anyhow!("no frames for {:?}", cfg.stale_after))?
                else {
                    anyhow::bail!("socket closed");
                };
                let text = match frame? {
                    Message::Text(t) => t,
                    Message::Close(_) => anyhow::bail!("socket closed by peer"),
                    _ => continue,
                };
                let received_at = Utc::now();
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
        if tx
            .send(Event::Disconnected(key, products.clone()))
            .await
            .is_err()
        {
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
    stats: Stats,
    started_at: DateTime<Utc>,
    requirements_version: Option<String>,
}

impl Actor {
    fn handle(&mut self, event: Event) {
        match event {
            Event::Connected(key) => {
                let _ = self.pipeline.set_close_source_active(key, true);
                let s = self.stats.shards.entry(key.0).or_default();
                s.connected = true;
            }
            Event::Disconnected(key, products) => {
                let _ = self.pipeline.set_close_source_active(key, false);
                if let Err(e) = self
                    .pipeline
                    .quarantine_products(&products, Utc::now(), true)
                {
                    self.stats.last_error = Some(e.to_string());
                }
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
                self.stats.messages += 1;
                self.stats.trades += parsed.trades.len() as u64;
                let s = self.stats.shards.entry(key.0).or_default();
                s.messages += 1;
                s.products = products.len();
                match self.pipeline.process_trades(
                    &parsed.trades,
                    received_at,
                    Some(parsed.published_at),
                    Some(key),
                    &products,
                    parsed.heartbeat,
                ) {
                    Ok(published) => self.record_published(&published),
                    Err(e) => {
                        self.stats.pipeline_errors += 1;
                        self.stats.last_error = Some(e.to_string());
                    }
                }
            }
        }
    }

    fn record_published(&mut self, published: &[ClosedCandle]) {
        for c in published {
            *self.stats.published.entry(c.timeframe.clone()).or_insert(0) += 1;
            self.dirty
                .insert((c.product_id.clone(), c.timeframe.clone()));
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

    /// Checkpoint every touched series: newest stored candle + bounded history.
    async fn flush_checkpoints(&mut self) {
        if self.dirty.is_empty() {
            return;
        }
        let mut latest = Vec::new();
        let mut histories = HashMap::new();
        for (p, t) in self.dirty.drain() {
            let history = self.pipeline.store.history(&p, &t);
            if let Some(last) = history.last() {
                latest.push(last.clone());
                histories.insert((p, t), history.to_vec());
            }
        }
        match self
            .checkpoints
            .save_checkpoints(&latest, &histories, Some(Duration::from_secs(5)))
            .await
        {
            Ok(()) => self.stats.checkpoint_writes += latest.len() as u64,
            Err(e) => {
                self.stats.checkpoint_failures += 1;
                self.stats.last_error = Some(e.to_string());
                // Retry next tick: the store still holds the content.
                self.dirty
                    .extend(latest.into_iter().map(|c| (c.product_id, c.timeframe)));
            }
        }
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
            "version": env!("CARGO_PKG_VERSION"),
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
            "last_error": self.stats.last_error,
            "rss_bytes": rss_bytes(),
            "shards": shards,
        })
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
    let mut actor = Actor {
        cfg: cfg.clone(),
        pipeline: StreamCandlePipeline::new(cfg.allowed_lateness_seconds, CLOSE_SETTLE_SECONDS),
        checkpoints: CandleCheckpointStore::new(
            redis.clone(),
            cfg.checkpoint_ttl_seconds,
            cfg.namespace.clone(),
        )?,
        redis: redis.clone(),
        dirty: HashSet::new(),
        stats: Stats::default(),
        started_at: Utc::now(),
        requirements_version: None,
    };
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
        let plan = Arc::new(build_product_subscription_plan(
            &fetch_products(&http, &cfg.api_url).await?,
        ));
        let requirements = streamable(&doc, &plan);
        actor.configure(&requirements, &plan)?;
        actor.requirements_version = Some(doc.version.clone());
        let products: Vec<String> = {
            let set: std::collections::BTreeSet<String> =
                requirements.iter().map(|((p, _), _)| p.clone()).collect();
            set.into_iter().collect()
        };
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
                tokio::spawn(run_shard(
                    cfg.clone(),
                    i as i64,
                    Arc::new(shard),
                    plan.clone(),
                    tx.clone(),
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
                _ = checkpoint_tick.tick() => actor.flush_checkpoints().await,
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
        // Drain disconnect bookkeeping so sources are closed and open buckets quarantined.
        for key in actor.stats.shards.keys().copied().collect::<Vec<_>>() {
            let _ = actor.pipeline.set_close_source_active((key, 0), false);
            actor.stats.shards.entry(key).or_default().connected = false;
        }
        actor.flush_checkpoints().await;
        actor.publish_health().await;
        if !reshard {
            return Ok(());
        }
        tracing::info!("stream: required products changed; re-sharding");
    }
}
