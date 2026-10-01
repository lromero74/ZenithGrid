//! Port of `app/services/friend_request_limiter.py::allow_friend_request`.
//!
//! Process-local sliding-window limiter keyed by user id (20 requests per
//! hour), exactly like Python's module-level dict (including multi-process
//! non-sharing). The route turns a refusal into a bare 429 (no `Retry-After`
//! header), identical status/body/headers to Python's `HTTPException`.

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

pub const MAX_REQUESTS_PER_WINDOW: usize = 20;
pub const WINDOW_SECONDS: f64 = 3600.0;

struct Limiter {
    attempts: HashMap<i32, Vec<f64>>,
    last_prune: f64,
}

static LIMITER: LazyLock<Mutex<Limiter>> = LazyLock::new(|| {
    Mutex::new(Limiter {
        attempts: HashMap::new(),
        last_prune: 0.0,
    })
});

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

/// Record and allow one friend request, or refuse it once the user has sent
/// `MAX_REQUESTS_PER_WINDOW` within `WINDOW_SECONDS`. Idle users are pruned
/// on the request path at most once per window, like Python.
pub fn allow_friend_request(user_id: i32) -> bool {
    let now = now_secs();
    let mut limiter = LIMITER.lock().expect("friend-request limiter");
    if now - limiter.last_prune >= WINDOW_SECONDS {
        limiter.last_prune = now;
        let cutoff = now - WINDOW_SECONDS;
        limiter
            .attempts
            .retain(|_, times| times.iter().any(|t| *t > cutoff));
    }
    let cutoff = now - WINDOW_SECONDS;
    let attempts = limiter.attempts.entry(user_id).or_default();
    attempts.retain(|t| *t > cutoff);
    if attempts.len() >= MAX_REQUESTS_PER_WINDOW {
        return false;
    }
    attempts.push(now);
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn allows_twenty_then_refuses() {
        // No other test touches this limiter's static state.
        let user = 987_654_321;
        for _ in 0..MAX_REQUESTS_PER_WINDOW {
            assert!(allow_friend_request(user));
        }
        assert!(!allow_friend_request(user));
    }
}
