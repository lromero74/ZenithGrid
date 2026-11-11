//! Port of `app/services/user_rate_limit.py::check_user_rate_limit`.
//!
//! Process-local sliding-window limiter keyed by `(user_id, bucket)`, exactly
//! like Python's module-level dict (including multi-process non-sharing).
//! Raises 429 with a `Retry-After` header, identical status/body/headers.

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

use crate::error::ApiError;

type BucketMap = HashMap<(i32, String), Vec<f64>>;

static BUCKETS: LazyLock<Mutex<BucketMap>> = LazyLock::new(|| Mutex::new(HashMap::new()));

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

/// Raise 429 if `user_id` exceeded `max_requests` in the last
/// `window_seconds` for `bucket`; otherwise record the request.
pub fn check_user_rate_limit(
    user_id: i32,
    bucket: &str,
    max_requests: usize,
    window_seconds: f64,
    message: &str,
) -> Result<(), ApiError> {
    let now = now_secs();
    let cutoff = now - window_seconds;
    let mut buckets = BUCKETS.lock().expect("rate-limit buckets");
    let timestamps = buckets.entry((user_id, bucket.to_string())).or_default();
    timestamps.retain(|t| *t > cutoff);
    if timestamps.len() >= max_requests {
        let retry_after = (window_seconds - (now - timestamps[0])) as u64 + 1;
        return Err(ApiError::rate_limited(message, retry_after.max(1)));
    }
    timestamps.push(now);
    Ok(())
}

/// `record_user_failure`: count a failed attempt under `fail:<bucket>` and
/// raise 429 once `max_failures` is reached within `window_seconds`. Call only
/// on failures; the failing attempt itself is the one that gets the 429.
pub fn record_user_failure(
    user_id: i32,
    bucket: &str,
    max_failures: usize,
    window_seconds: f64,
    message: &str,
) -> Result<(), ApiError> {
    let now = now_secs();
    let cutoff = now - window_seconds;
    let mut buckets = BUCKETS.lock().expect("rate-limit buckets");
    let timestamps = buckets
        .entry((user_id, format!("fail:{bucket}")))
        .or_default();
    timestamps.retain(|t| *t > cutoff);
    timestamps.push(now);
    if timestamps.len() >= max_failures {
        let retry_after = (window_seconds - (now - timestamps[0])) as u64 + 1;
        return Err(ApiError::rate_limited(message, retry_after.max(1)));
    }
    Ok(())
}

/// `clear_user_failures`: forget the failure count after a success.
pub fn clear_user_failures(user_id: i32, bucket: &str) {
    BUCKETS
        .lock()
        .expect("rate-limit buckets")
        .remove(&(user_id, format!("fail:{bucket}")));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn allows_under_limit_then_429s_with_retry_after() {
        let bucket = format!("test-{}", now_secs());
        for _ in 0..3 {
            assert!(check_user_rate_limit(424242, &bucket, 3, 3600.0, "slow down").is_ok());
        }
        let err = check_user_rate_limit(424242, &bucket, 3, 3600.0, "slow down").unwrap_err();
        assert_eq!(err.status, axum::http::StatusCode::TOO_MANY_REQUESTS);
        assert!(err.retry_after.is_some_and(|r| (3599..=3601).contains(&r)));
    }
}
