//! Fail-closed Redis lease that permits exactly one trading process.
//!
//! Rust port of `backend/app/services/trading_leader.py`. Same key, same token-checked
//! Lua renew/release, same SET NX EX acquire. Differences, all stricter:
//! - The local window starts at the moment the request is sent, not when the reply arrives.
//! - Renewal refuses to call Redis once the local window has closed.
//! - A renew call that outlives the remaining window is abandoned and treated as expired.
//!
//! Losing the lease does not exit the process here. `wait_lost` reports the loss and the
//! caller must stop trading. `assert_held` is the fence to check before side effects.

use std::sync::{Arc, Mutex};
use std::time::Duration;

use async_trait::async_trait;
use thiserror::Error;
use tokio::sync::watch;
use tokio::task::JoinHandle;
use tokio::time::{Instant, sleep, timeout};
use uuid::Uuid;

pub const TRADING_LEADER_KEY: &str = "zenith:trading-leader";

const RENEW_SCRIPT: &str = "
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('expire', KEYS[1], ARGV[2])
end
return 0
";
const RELEASE_SCRIPT: &str = "
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
end
return 0
";

#[derive(Debug, Clone, PartialEq, Eq, Error)]
pub enum LeaseError {
    #[error("another trading process is already active")]
    Contended,
    #[error("trading leader lease lost to another owner")]
    Lost,
    #[error("trading leader lease window expired without a successful renewal")]
    Expired,
    #[error("invalid trading leader lease config: {0}")]
    InvalidConfig(String),
    #[error("trading leader lease store error: {0}")]
    Store(String),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RenewOutcome {
    Renewed,
    /// Transient store error inside the window; the next tick retries.
    Retry(String),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LeaseConfig {
    pub key: String,
    pub ttl: Duration,
    pub renew_interval: Duration,
}

impl LeaseConfig {
    /// Production defaults, matching the Python trader (30s TTL, renew every 10s).
    pub fn trading_leader() -> Self {
        Self {
            key: TRADING_LEADER_KEY.to_owned(),
            ttl: Duration::from_secs(30),
            renew_interval: Duration::from_secs(10),
        }
    }

    fn validate(&self) -> Result<u64, LeaseError> {
        if self.ttl.subsec_nanos() != 0 || self.ttl.as_secs() == 0 {
            return Err(LeaseError::InvalidConfig(
                "ttl must be a whole number of seconds >= 1".to_owned(),
            ));
        }
        if self.renew_interval.is_zero() || self.renew_interval >= self.ttl {
            return Err(LeaseError::InvalidConfig(
                "renew_interval must be > 0 and < ttl".to_owned(),
            ));
        }
        Ok(self.ttl.as_secs())
    }
}

/// Redis operations the lease needs. Implemented by [`RedisLeaseStore`] and by test fakes.
#[async_trait]
pub trait LeaseStore: Send + Sync {
    /// `SET key token NX EX ttl`: true when this call created the key.
    async fn set_if_absent(&self, key: &str, token: &str, ttl_seconds: u64)
    -> Result<bool, String>;
    /// Token-checked `EXPIRE`: true when the key still held `token` and was extended.
    async fn renew(&self, key: &str, token: &str, ttl_seconds: u64) -> Result<bool, String>;
    /// Token-checked `DEL`: true when the key held `token` and was deleted.
    async fn release(&self, key: &str, token: &str) -> Result<bool, String>;
}

/// Monotonic clock, injectable so the fail-closed window can be tested without sleeping.
pub trait LeaseClock: Send + Sync {
    fn now(&self) -> Instant;
}

pub struct SystemClock;

impl LeaseClock for SystemClock {
    fn now(&self) -> Instant {
        Instant::now()
    }
}

/// Redis-backed store over one multiplexed connection.
pub struct RedisLeaseStore {
    connection: redis::aio::MultiplexedConnection,
}

impl RedisLeaseStore {
    pub async fn connect(url: &str) -> Result<Self, String> {
        let client = redis::Client::open(url).map_err(|error| error.to_string())?;
        let connection = client
            .get_multiplexed_async_connection()
            .await
            .map_err(|error| error.to_string())?;
        Ok(Self { connection })
    }
}

#[async_trait]
impl LeaseStore for RedisLeaseStore {
    async fn set_if_absent(
        &self,
        key: &str,
        token: &str,
        ttl_seconds: u64,
    ) -> Result<bool, String> {
        let mut connection = self.connection.clone();
        let reply: Option<String> = redis::cmd("SET")
            .arg(key)
            .arg(token)
            .arg("NX")
            .arg("EX")
            .arg(ttl_seconds)
            .query_async(&mut connection)
            .await
            .map_err(|error| error.to_string())?;
        Ok(reply.is_some())
    }

    async fn renew(&self, key: &str, token: &str, ttl_seconds: u64) -> Result<bool, String> {
        let mut connection = self.connection.clone();
        let extended: i64 = redis::cmd("EVAL")
            .arg(RENEW_SCRIPT)
            .arg(1)
            .arg(key)
            .arg(token)
            .arg(ttl_seconds)
            .query_async(&mut connection)
            .await
            .map_err(|error| error.to_string())?;
        Ok(extended != 0)
    }

    async fn release(&self, key: &str, token: &str) -> Result<bool, String> {
        let mut connection = self.connection.clone();
        let deleted: i64 = redis::cmd("EVAL")
            .arg(RELEASE_SCRIPT)
            .arg(1)
            .arg(key)
            .arg(token)
            .query_async(&mut connection)
            .await
            .map_err(|error| error.to_string())?;
        Ok(deleted != 0)
    }
}

struct Window {
    deadline: Instant,
    loss: Option<LeaseError>,
}

struct Inner {
    store: Arc<dyn LeaseStore>,
    clock: Arc<dyn LeaseClock>,
    key: String,
    token: String,
    ttl: Duration,
    ttl_seconds: u64,
    renew_interval: Duration,
    window: Mutex<Window>,
    loss_tx: watch::Sender<Option<LeaseError>>,
}

impl Inner {
    fn deadline(&self) -> Instant {
        self.window.lock().unwrap().deadline
    }

    /// Latches the first loss for good and notifies waiters; later losses do not overwrite it.
    fn latch(&self, window: &mut Window, error: LeaseError) {
        if window.loss.is_none() {
            window.loss = Some(error.clone());
            self.loss_tx.send_replace(Some(error));
        }
    }

    fn record_loss(&self, error: LeaseError) {
        self.latch(&mut self.window.lock().unwrap(), error);
    }

    fn held(&self) -> Result<(), LeaseError> {
        let mut window = self.window.lock().unwrap();
        if let Some(loss) = &window.loss {
            return Err(loss.clone());
        }
        if self.clock.now() >= window.deadline {
            // Observing the closed window latches it: no later renewal may revive this lease.
            self.latch(&mut window, LeaseError::Expired);
            return Err(LeaseError::Expired);
        }
        Ok(())
    }

    /// Accepts a successful renewal only if no loss is latched and the window is still open
    /// when the success is observed. A late success past the window is rejected and latched.
    fn accept_renewal(&self, sent_at: Instant) -> Result<RenewOutcome, LeaseError> {
        let mut window = self.window.lock().unwrap();
        if let Some(loss) = &window.loss {
            return Err(loss.clone());
        }
        if self.clock.now() >= window.deadline {
            self.latch(&mut window, LeaseError::Expired);
            return Err(LeaseError::Expired);
        }
        window.deadline = window.deadline.max(sent_at + self.ttl);
        Ok(RenewOutcome::Renewed)
    }

    /// One renewal attempt; any error is recorded as the loss before it is returned.
    async fn renew_once(&self) -> Result<RenewOutcome, LeaseError> {
        let outcome = self.renew_attempt().await;
        if let Err(error) = &outcome {
            self.record_loss(error.clone());
        }
        outcome
    }

    async fn renew_attempt(&self) -> Result<RenewOutcome, LeaseError> {
        if let Some(loss) = self.window.lock().unwrap().loss.clone() {
            return Err(loss);
        }
        let started = self.clock.now();
        let remaining = self.deadline().saturating_duration_since(started);
        if remaining.is_zero() {
            return Err(LeaseError::Expired);
        }
        let call = self.store.renew(&self.key, &self.token, self.ttl_seconds);
        match timeout(remaining, call).await {
            // The whole remaining window elapsed without an answer: the lease can no longer be guaranteed.
            Err(_elapsed) => Err(LeaseError::Expired),
            Ok(Ok(true)) => self.accept_renewal(started),
            Ok(Ok(false)) => Err(LeaseError::Lost),
            Ok(Err(error)) => {
                if self.clock.now() >= self.deadline() {
                    Err(LeaseError::Expired)
                } else {
                    Ok(RenewOutcome::Retry(error))
                }
            }
        }
    }
}

async fn run_renewal(inner: Arc<Inner>) {
    loop {
        sleep(inner.renew_interval).await;
        match inner.renew_once().await {
            Ok(RenewOutcome::Renewed) => {}
            Ok(RenewOutcome::Retry(error)) => {
                tracing::warn!(key = %inner.key, "trading leader renewal error, will retry: {error}");
            }
            Err(error) => {
                tracing::error!(key = %inner.key, "trading leader lease lost, fail-closed: {error}");
                return;
            }
        }
    }
}

/// Owns one token-checked lease. Dropping it stops renewal but does not delete the key,
/// so the lease expires on its own; call [`TraderLease::release`] for a prompt handover.
pub struct TraderLease {
    inner: Arc<Inner>,
    renew_task: JoinHandle<()>,
}

impl TraderLease {
    pub async fn acquire(
        store: Arc<dyn LeaseStore>,
        clock: Arc<dyn LeaseClock>,
        config: LeaseConfig,
    ) -> Result<Self, LeaseError> {
        let ttl_seconds = config.validate()?;
        let token = Uuid::new_v4().to_string();
        let sent_at = clock.now();
        let acquired = store
            .set_if_absent(&config.key, &token, ttl_seconds)
            .await
            .map_err(LeaseError::Store)?;
        if !acquired {
            return Err(LeaseError::Contended);
        }
        let (loss_tx, _loss_rx) = watch::channel(None);
        let inner = Arc::new(Inner {
            store,
            clock,
            key: config.key,
            token,
            ttl: config.ttl,
            ttl_seconds,
            renew_interval: config.renew_interval,
            window: Mutex::new(Window {
                deadline: sent_at + config.ttl,
                loss: None,
            }),
            loss_tx,
        });
        let renew_task = tokio::spawn(run_renewal(inner.clone()));
        Ok(Self { inner, renew_task })
    }

    pub fn token(&self) -> &str {
        &self.inner.token
    }

    /// Fence to check before any trading side effect.
    pub fn assert_held(&self) -> Result<(), LeaseError> {
        self.inner.held()
    }

    /// Explicit renewal attempt, the same one the background loop runs each tick.
    pub async fn renew_once(&self) -> Result<RenewOutcome, LeaseError> {
        self.inner.renew_once().await
    }

    /// Resolves with the loss once renewal has failed fatally. Returns immediately if already lost.
    pub async fn wait_lost(&self) -> LeaseError {
        let mut loss_rx = self.inner.loss_tx.subscribe();
        match loss_rx.wait_for(Option::is_some).await {
            Ok(loss) => loss.clone().unwrap_or(LeaseError::Lost),
            Err(_closed) => LeaseError::Lost,
        }
    }

    /// Stops renewal, then deletes the key only if it still holds this lease's token.
    /// Returns false when another owner holds the key, which is left untouched.
    pub async fn release(self) -> Result<bool, LeaseError> {
        self.renew_task.abort();
        self.inner
            .store
            .release(&self.inner.key, &self.inner.token)
            .await
            .map_err(LeaseError::Store)
    }
}

impl Drop for TraderLease {
    fn drop(&mut self) {
        self.renew_task.abort();
    }
}
