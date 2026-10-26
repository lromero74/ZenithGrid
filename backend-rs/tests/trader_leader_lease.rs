//! Single-trader ownership lease: contention, token checks, renewal, fail-closed, release safety.

mod common;

use common::start_redis;
use std::collections::VecDeque;
use std::future::pending;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::time::{Instant, sleep, timeout};
use zenith::trader_leader_lease::{
    LeaseClock, LeaseConfig, LeaseError, LeaseStore, RedisLeaseStore, RenewOutcome,
    TRADING_LEADER_KEY, TraderLease,
};

#[derive(Default)]
struct FakeState {
    value: Option<String>,
    renew_calls: usize,
    ttl_seen: Vec<u64>,
    fail_next: VecDeque<String>,
    hang_renew: bool,
    clock_bump: Option<(Arc<ManualClock>, Duration)>,
}

#[derive(Default)]
struct FakeStore {
    state: Mutex<FakeState>,
}

impl FakeStore {
    fn value(&self) -> Option<String> {
        self.state.lock().unwrap().value.clone()
    }
    fn set_value(&self, value: Option<&str>) {
        self.state.lock().unwrap().value = value.map(str::to_owned);
    }
    fn fail_next_renew(&self, message: &str) {
        self.state
            .lock()
            .unwrap()
            .fail_next
            .push_back(message.to_owned());
    }
    fn hang_renew(&self) {
        self.state.lock().unwrap().hang_renew = true;
    }
    /// The next successful renew takes `by` of clock time to answer (a delayed success).
    fn delay_success_by(&self, clock: Arc<ManualClock>, by: Duration) {
        self.state.lock().unwrap().clock_bump = Some((clock, by));
    }
    fn renew_calls(&self) -> usize {
        self.state.lock().unwrap().renew_calls
    }
    fn last_ttl(&self) -> u64 {
        *self.state.lock().unwrap().ttl_seen.last().unwrap()
    }
}

#[async_trait::async_trait]
impl LeaseStore for FakeStore {
    async fn set_if_absent(
        &self,
        _key: &str,
        token: &str,
        ttl_seconds: u64,
    ) -> Result<bool, String> {
        let mut state = self.state.lock().unwrap();
        state.ttl_seen.push(ttl_seconds);
        if state.value.is_some() {
            return Ok(false);
        }
        state.value = Some(token.to_owned());
        Ok(true)
    }

    async fn renew(&self, _key: &str, token: &str, ttl_seconds: u64) -> Result<bool, String> {
        let hang = {
            let mut state = self.state.lock().unwrap();
            state.renew_calls += 1;
            state.ttl_seen.push(ttl_seconds);
            state.hang_renew
        };
        if hang {
            pending::<()>().await;
        }
        let mut state = self.state.lock().unwrap();
        if let Some(message) = state.fail_next.pop_front() {
            return Err(message);
        }
        let owned = state.value.as_deref() == Some(token);
        if let Some((clock, by)) = state.clock_bump.take() {
            clock.advance(by);
        }
        Ok(owned)
    }

    async fn release(&self, _key: &str, token: &str) -> Result<bool, String> {
        let mut state = self.state.lock().unwrap();
        if state.value.as_deref() == Some(token) {
            state.value = None;
            return Ok(true);
        }
        Ok(false)
    }
}

struct ManualClock {
    now: Mutex<Instant>,
}

impl ManualClock {
    fn new() -> Arc<Self> {
        Arc::new(Self {
            now: Mutex::new(Instant::now()),
        })
    }
    fn advance(&self, by: Duration) {
        let mut now = self.now.lock().unwrap();
        *now += by;
    }
}

impl LeaseClock for ManualClock {
    fn now(&self) -> Instant {
        *self.now.lock().unwrap()
    }
}

fn config(ttl_secs: u64, renew_ms: u64) -> LeaseConfig {
    LeaseConfig {
        key: TRADING_LEADER_KEY.to_owned(),
        ttl: Duration::from_secs(ttl_secs),
        renew_interval: Duration::from_millis(renew_ms),
    }
}

/// Long renew interval keeps the background loop quiet so tests drive renewal explicitly.
fn quiet_config() -> LeaseConfig {
    config(30, 29_000)
}

async fn acquire(
    store: &Arc<FakeStore>,
    clock: &Arc<ManualClock>,
    cfg: LeaseConfig,
) -> Result<TraderLease, LeaseError> {
    TraderLease::acquire(store.clone(), clock.clone(), cfg).await
}

#[tokio::test]
async fn acquire_on_free_key_sets_owner_and_ttl_in_whole_seconds() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, quiet_config()).await.unwrap();

    assert_eq!(store.value().as_deref(), Some(lease.token()));
    assert_eq!(store.last_ttl(), 30);
    assert_eq!(TRADING_LEADER_KEY, "zenith:trading-leader");
    assert!(lease.assert_held().is_ok());
}

#[test]
fn production_defaults_match_python_trader() {
    let defaults = LeaseConfig::trading_leader();

    assert_eq!(defaults.key, "zenith:trading-leader");
    assert_eq!(defaults.ttl, Duration::from_secs(30));
    assert_eq!(defaults.renew_interval, Duration::from_secs(10));
}

#[tokio::test]
async fn second_acquire_is_contended_and_does_not_replace_owner() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let first = acquire(&store, &clock, quiet_config()).await.unwrap();
    let second = acquire(&store, &clock, quiet_config()).await;

    assert!(matches!(second, Err(LeaseError::Contended)));
    assert_eq!(store.value().as_deref(), Some(first.token()));
}

#[tokio::test]
async fn each_acquire_gets_a_unique_token() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let first = acquire(&store, &clock, quiet_config()).await.unwrap();
    let first_token = first.token().to_owned();
    first.release().await.unwrap();
    let second = acquire(&store, &clock, quiet_config()).await.unwrap();

    assert_ne!(first_token, second.token());
}

#[tokio::test]
async fn invalid_config_is_rejected_before_touching_redis() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();

    let zero_ttl = acquire(&store, &clock, config(0, 10)).await;
    assert!(matches!(zero_ttl, Err(LeaseError::InvalidConfig(_))));
    let renew_not_below_ttl = acquire(&store, &clock, config(30, 30_000)).await;
    assert!(matches!(
        renew_not_below_ttl,
        Err(LeaseError::InvalidConfig(_))
    ));
    let sub_second_ttl = LeaseConfig {
        key: TRADING_LEADER_KEY.to_owned(),
        ttl: Duration::from_millis(500),
        renew_interval: Duration::from_millis(100),
    };
    assert!(matches!(
        acquire(&store, &clock, sub_second_ttl).await,
        Err(LeaseError::InvalidConfig(_))
    ));

    assert_eq!(store.value(), None);
}

#[tokio::test]
async fn renewal_extends_window_from_send_time() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, quiet_config()).await.unwrap();

    clock.advance(Duration::from_secs(20));
    assert!(matches!(
        lease.renew_once().await,
        Ok(RenewOutcome::Renewed)
    ));
    clock.advance(Duration::from_secs(20));

    // 40s since acquire, but only 20s since the last successful renewal.
    assert!(lease.assert_held().is_ok());
    assert_eq!(store.renew_calls(), 1);
}

#[tokio::test]
async fn token_mismatch_on_renew_is_lost_and_fences_side_effects() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, quiet_config()).await.unwrap();

    store.set_value(Some("someone-else"));
    let outcome = lease.renew_once().await;

    assert!(matches!(outcome, Err(LeaseError::Lost)));
    assert!(matches!(lease.assert_held(), Err(LeaseError::Lost)));
    assert_eq!(store.value().as_deref(), Some("someone-else"));
}

#[tokio::test]
async fn transient_renew_error_inside_window_is_retried_not_fatal() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, quiet_config()).await.unwrap();

    store.fail_next_renew("connection reset");
    clock.advance(Duration::from_secs(10));
    let outcome = lease.renew_once().await;

    assert!(
        matches!(outcome, Ok(RenewOutcome::Retry(ref message)) if message.contains("connection reset"))
    );
    assert!(lease.assert_held().is_ok());
    // The retry succeeds once Redis recovers.
    assert!(matches!(
        lease.renew_once().await,
        Ok(RenewOutcome::Renewed)
    ));
}

#[tokio::test]
async fn transient_renew_error_after_window_fails_closed() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, quiet_config()).await.unwrap();

    store.fail_next_renew("connection reset");
    clock.advance(Duration::from_secs(30));
    let outcome = lease.renew_once().await;

    assert!(matches!(outcome, Err(LeaseError::Expired)));
    assert!(matches!(lease.assert_held(), Err(LeaseError::Expired)));
}

#[tokio::test]
async fn renew_after_window_fails_closed_without_calling_redis() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, quiet_config()).await.unwrap();

    clock.advance(Duration::from_secs(31));
    let outcome = lease.renew_once().await;

    assert!(matches!(outcome, Err(LeaseError::Expired)));
    assert_eq!(store.renew_calls(), 0);
}

#[tokio::test]
async fn hanging_renew_is_bounded_by_the_remaining_window() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, config(1, 500)).await.unwrap();

    store.hang_renew();
    let outcome = timeout(Duration::from_secs(5), lease.renew_once())
        .await
        .expect("renew must not hang");

    assert!(matches!(outcome, Err(LeaseError::Expired)));
}

#[tokio::test]
async fn renewal_loop_reports_loss_to_waiters() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, config(30, 10)).await.unwrap();

    store.set_value(Some("usurper"));
    let loss = timeout(Duration::from_secs(5), lease.wait_lost())
        .await
        .expect("loss must be reported");

    assert_eq!(loss, LeaseError::Lost);
    assert!(matches!(lease.assert_held(), Err(LeaseError::Lost)));
}

#[tokio::test]
async fn release_with_matching_token_frees_key_for_next_owner() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, quiet_config()).await.unwrap();

    assert!(lease.release().await.unwrap());
    assert_eq!(store.value(), None);
    assert!(acquire(&store, &clock, quiet_config()).await.is_ok());
}

#[tokio::test]
async fn release_after_takeover_never_deletes_the_new_owner() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, quiet_config()).await.unwrap();

    store.set_value(Some("new-owner"));
    assert!(!lease.release().await.unwrap());
    assert_eq!(store.value().as_deref(), Some("new-owner"));
}

#[tokio::test]
async fn dropping_lease_stops_renewal() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, config(30, 5)).await.unwrap();

    sleep(Duration::from_millis(40)).await;
    drop(lease);
    sleep(Duration::from_millis(20)).await;
    let calls_after_drop = store.renew_calls();
    sleep(Duration::from_millis(60)).await;

    assert!(calls_after_drop > 0);
    assert_eq!(store.renew_calls(), calls_after_drop);
}

#[tokio::test]
async fn expired_fence_latches_and_blocks_a_later_renewal() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, quiet_config()).await.unwrap();

    clock.advance(Duration::from_secs(31));
    assert!(matches!(lease.assert_held(), Err(LeaseError::Expired)));

    // Ownership is still in Redis, but the window was observed closed: no renewal may revive it.
    assert!(matches!(lease.renew_once().await, Err(LeaseError::Expired)));
    assert_eq!(store.renew_calls(), 0);
    assert!(matches!(lease.assert_held(), Err(LeaseError::Expired)));
    assert_eq!(lease.wait_lost().await, LeaseError::Expired);
}

#[tokio::test]
async fn delayed_renew_success_after_window_is_rejected_and_stays_fenced() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, quiet_config()).await.unwrap();

    // The renew started inside the window, but its success only arrives after the window closed.
    store.delay_success_by(clock.clone(), Duration::from_secs(31));
    assert!(matches!(lease.renew_once().await, Err(LeaseError::Expired)));

    // The late success must not extend the window: the fence and waiters all see the latched loss.
    assert!(matches!(lease.assert_held(), Err(LeaseError::Expired)));
    assert_eq!(lease.wait_lost().await, LeaseError::Expired);
    assert!(matches!(lease.renew_once().await, Err(LeaseError::Expired)));
    assert_eq!(store.renew_calls(), 1);
}

#[tokio::test]
async fn loss_notification_fires_for_a_fenced_lease_without_renewal_loop() {
    let store = Arc::new(FakeStore::default());
    let clock = ManualClock::new();
    let lease = acquire(&store, &clock, quiet_config()).await.unwrap();

    clock.advance(Duration::from_secs(31));
    assert!(matches!(lease.assert_held(), Err(LeaseError::Expired)));
    let loss = timeout(Duration::from_secs(5), lease.wait_lost())
        .await
        .expect("fenced lease must notify waiters");

    assert_eq!(loss, LeaseError::Expired);
}

async fn redis_store() -> (common::Server, Arc<RedisLeaseStore>) {
    let server = start_redis();
    let url = format!("redis://127.0.0.1:{}/", server.port);
    let store = RedisLeaseStore::connect(&url)
        .await
        .expect("connect to redis-server");
    (server, Arc::new(store))
}

fn system_clock() -> Arc<dyn LeaseClock> {
    Arc::new(zenith::trader_leader_lease::SystemClock)
}

#[tokio::test]
async fn redis_contention_then_release_hands_over() {
    let (_server, store) = redis_store().await;
    let first = TraderLease::acquire(store.clone(), system_clock(), config(30, 29_000))
        .await
        .unwrap();

    let contended = TraderLease::acquire(store.clone(), system_clock(), config(30, 29_000)).await;
    assert!(matches!(contended, Err(LeaseError::Contended)));

    assert!(first.release().await.unwrap());
    let second = TraderLease::acquire(store.clone(), system_clock(), config(30, 29_000)).await;
    assert!(second.is_ok());
}

#[tokio::test]
async fn redis_renew_detects_foreign_owner_and_release_leaves_it_alone() {
    let (server, store) = redis_store().await;
    let lease = TraderLease::acquire(store.clone(), system_clock(), config(30, 29_000))
        .await
        .unwrap();

    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let mut conn = client.get_multiplexed_async_connection().await.unwrap();
    let _: () = redis::cmd("SET")
        .arg(TRADING_LEADER_KEY)
        .arg("foreign")
        .query_async(&mut conn)
        .await
        .unwrap();

    assert!(matches!(lease.renew_once().await, Err(LeaseError::Lost)));
    assert!(!lease.release().await.unwrap());
    let owner: Option<String> = redis::cmd("GET")
        .arg(TRADING_LEADER_KEY)
        .query_async(&mut conn)
        .await
        .unwrap();
    assert_eq!(owner.as_deref(), Some("foreign"));
}

#[tokio::test]
async fn redis_unrenewed_lease_expires_and_next_owner_can_acquire() {
    let (server, store) = redis_store().await;
    let lease = TraderLease::acquire(store.clone(), system_clock(), config(1, 500))
        .await
        .unwrap();
    // Dropping stops renewal, so the key must expire on its own TTL.
    drop(lease);

    sleep(Duration::from_millis(1_200)).await;

    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let mut conn = client.get_multiplexed_async_connection().await.unwrap();
    let owner: Option<String> = redis::cmd("GET")
        .arg(TRADING_LEADER_KEY)
        .query_async(&mut conn)
        .await
        .unwrap();
    assert_eq!(owner, None);
    let next = TraderLease::acquire(store.clone(), system_clock(), config(30, 29_000)).await;
    assert!(next.is_ok());
}
