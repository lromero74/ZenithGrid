//! Port of the offline-capable routes in app/routers/system_router.py
//! (version, changelog, brand image), app/accounts_routers/account_value_router.py
//! (history / latest / activity), app/routers/transfers_router.py (list /
//! create / delete / summary / recent-summary), app/routers/paper_trading_router.py,
//! and the DB-only routes of app/routers/prop_guard_router.py (status / reset /
//! history).
//!
//! Fidelity notes (checked against the Python sources):
//! - `GET /api/changelog` rebuilds a process-global cache exactly like Python's
//!   module-level `_changelog_cache` (git log + CHANGELOG.md overlay); the
//!   `git fetch` is best-effort with a timeout, so offline runs keep local tags.
//! - Paper balances round-trip through the exact `json.dumps` text layout
//!   (`{"BTC": 1.0, ...}` with `", "`/`": "` separators), because the parity
//!   suite compares the stored TEXT, not just the parsed object.
//! - `recent-summary` emits int `0` (not `0.0`) when both sides are empty:
//!   Python's `sum([])` starts from int `0`.
//! - Deliberately NOT ported here (need a live signed exchange client, live
//!   network, or in-process Python state — named, not dropped; see ledger
//!   PYTHON_ONLY): `POST /api/account-value/capture`, `GET
//!   /api/account-value/reservations`, `GET /api/account/aggregate-value`,
//!   `GET /api/account/balances`, `GET /api/account/portfolio`, `POST
//!   /api/account/sell-portfolio-to-base`, `POST /api/transfers/sync`, `POST
//!   /api/propguard/{id}/kill` (best-effort live liquidation), `GET
//!   /api/status`, `GET /api/dashboard`, the shutdown trio
//!   (`/api/system/shutdown-status`, `/prepare-shutdown`, `/cancel-shutdown`,
//!   all backed by the in-process shutdown-manager singleton), and the pair
//!   monitor (`/api/system/pair-monitor/status`, `/sync`, backed by the
//!   in-process monitor plus live Coinbase).

use std::sync::{LazyLock, Mutex};
use std::time::Duration;

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::http::{HeaderMap, StatusCode, header};
use axum::response::Response;
use axum::routing::{delete, get, post};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};

use crate::AppState;
use crate::access::accessible_account_ids;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::{Params, parse_py_datetime};
use crate::pyfmt::{py_repr_float, py_round};
use crate::pytime::{isoformat, opt_iso, utcnow};
use crate::routes::accounts::ACCOUNTS_WRITE;
use crate::version::is_release_tag;

/// Permission string of `Perm.ORDERS_WRITE` (guards the manual transfer routes).
pub const ORDERS_WRITE: &str = "orders:write";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/health", get(health_check))
        .route("/api/health/version", get(health_check))
        .route("/api/", get(root))
        .route("/api/brand", get(brand))
        .route("/api/version", get(get_version))
        .route("/api/changelog", get(get_changelog))
        .route("/api/brand/images/{filename}", get(get_brand_image))
        .route("/api/account-value/history", get(get_account_value_history))
        .route("/api/account-value/latest", get(get_latest_snapshot))
        .route("/api/account-value/activity", get(get_daily_activity))
        .route(
            "/api/transfers",
            get(list_transfers).post(create_manual_transfer),
        )
        .route("/api/transfers/summary", get(get_transfer_summary))
        .route("/api/transfers/recent-summary", get(get_recent_summary))
        .route("/api/transfers/{transfer_id}", delete(delete_transfer))
        .route("/api/paper-trading/balance", get(get_paper_balance))
        .route("/api/paper-trading/deposit", post(deposit_to_paper_account))
        .route("/api/paper-trading/reset", post(reset_paper_account))
        .route(
            "/api/paper-trading/withdraw",
            post(withdraw_from_paper_account),
        )
        .route(
            "/api/propguard/{account_id}/status",
            get(get_propguard_status),
        )
        .route("/api/propguard/{account_id}/reset", post(reset_kill_switch))
        .route(
            "/api/propguard/{account_id}/history",
            get(get_propguard_history),
        )
        .route("/api/performance/summary", get(get_performance_summary))
        .route("/api/performance/capacity", get(get_performance_capacity))
        .route("/api/performance/client", post(submit_client_performance))
}

/// GET /api/health, /api/health/version
async fn health_check(State(state): State<AppState>) -> Json<Value> {
    Json(json!({
        "status": "ok",
        "version": state.version.get(),
        "process_role": state.settings.process_role,
        "single_user_mode": state.settings.single_user_mode,
        "started_at": isoformat(&state.started_at),
    }))
}

/// GET /api/
async fn root(State(state): State<AppState>) -> Json<Value> {
    let current = state.version.get();
    let latest = state.version.latest_release_tag();
    let short_name = state
        .brand
        .get("shortName")
        .and_then(Value::as_str)
        .unwrap_or_default();
    Json(json!({
        "message": format!("{short_name} Trading API"),
        "status": "running",
        "version": current,
        "latest_version": latest,
        "update_available": state.version.is_update_available(&current, &latest),
        "startup_time": isoformat(&state.started_at),
    }))
}

/// GET /api/brand (public: needed before login)
async fn brand(State(state): State<AppState>) -> Json<Value> {
    Json((*state.brand).clone())
}

/// GET /api/version (public)
async fn get_version(State(state): State<AppState>) -> Json<Value> {
    Json(json!({ "version": state.version.get() }))
}

// ---------------------------------------------------------------------------
// Changelog (git tags + git log overlaid with CHANGELOG.md entries)
// ---------------------------------------------------------------------------

/// Mirror of system_router's module-level `_changelog_cache`.
#[derive(Default)]
struct ChangelogCache {
    latest_tag: Option<String>,
    versions: Vec<Value>,
}

static CHANGELOG_CACHE: LazyLock<Mutex<ChangelogCache>> =
    LazyLock::new(|| Mutex::new(ChangelogCache::default()));

/// Run git with a timeout; `None` covers spawn errors and timeouts
/// (Python's `FileNotFoundError`/`TimeoutExpired` paths, best-effort).
async fn run_git(root: &std::path::Path, args: &[&str], secs: u64) -> Option<std::process::Output> {
    let mut cmd = tokio::process::Command::new("git");
    cmd.args(args)
        .current_dir(root)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped());
    let child = cmd.spawn().ok()?;
    match tokio::time::timeout(Duration::from_secs(secs), child.wait_with_output()).await {
        Ok(Ok(out)) => Some(out),
        _ => None,
    }
}

/// system_router.release_tags: app `vX.Y.Z` tags from `git tag` output,
/// order preserved (rust-X.Y.Z strangler tags are not app versions).
fn release_tags(output: &str) -> Vec<String> {
    output
        .lines()
        .map(str::trim)
        .filter(|t| is_release_tag(t))
        .map(str::to_string)
        .collect()
}

/// `Merge .../...: ...` subjects are rollup noise, not changelog entries.
fn is_merge(subject: &str) -> bool {
    subject.starts_with("Merge ") && subject.split(':').next().is_some_and(|h| h.contains('/'))
}

/// system_router._CHANGELOG_VERSION_RE (`## [vX.Y.Z] - date` headers).
fn changelog_version_header(line: &str) -> Option<String> {
    let rest = line.strip_prefix("##")?;
    if !rest.starts_with(char::is_whitespace) {
        return None;
    }
    let mut rest = rest.trim_start();
    rest = rest.strip_prefix('[').unwrap_or(rest);
    let rest = rest.strip_prefix('v')?;
    let end = rest.find(|c: char| !c.is_ascii_digit() && c != '.')?;
    let (version, tail) = rest.split_at(end);
    if version.is_empty() {
        return None;
    }
    let tail_ok = tail.is_empty()
        || tail == "]"
        || tail.strip_prefix(']').is_some_and(|t| {
            let t = t.trim_start();
            t.starts_with('-') && (t.len() == 1 || t[1..].starts_with(char::is_whitespace))
        })
        || {
            let t = tail.trim_start();
            t.starts_with('-') && (t.len() == 1 || t[1..].starts_with(char::is_whitespace))
        };
    if !tail_ok {
        return None;
    }
    Some(format!("v{version}"))
}

/// system_router.parse_changelog_markdown: Keep-a-Changelog text into
/// `{version: [entry, ...]}` (bullets only, continuations joined).
fn parse_changelog_markdown(text: &str) -> Map<String, Value> {
    let mut entries = Map::new();
    let mut current: Option<String> = None;
    let mut current_items: Vec<String> = Vec::new();
    let mut current_item: Option<Vec<String>> = None;
    let flush_item = |current: &Option<String>,
                      current_items: &mut Vec<String>,
                      current_item: &mut Option<Vec<String>>| {
        if current.is_some()
            && let Some(item) = current_item.take()
        {
            current_items.push(item.join(" "));
        }
    };
    for raw_line in text.lines() {
        let line = raw_line.trim_end();
        if let Some(v) = changelog_version_header(line) {
            flush_item(&current, &mut current_items, &mut current_item);
            if let Some(prev) = current.take() {
                entries.insert(
                    prev,
                    Value::Array(current_items.drain(..).map(Value::String).collect()),
                );
            }
            current = Some(v);
            continue;
        }
        if current.is_none() {
            continue;
        }
        let stripped = line.trim();
        if stripped.is_empty() || stripped.starts_with('#') {
            flush_item(&current, &mut current_items, &mut current_item);
            continue;
        }
        if let Some(body) = stripped
            .strip_prefix("- ")
            .or_else(|| stripped.strip_prefix("* "))
        {
            flush_item(&current, &mut current_items, &mut current_item);
            current_item = Some(vec![body.trim().to_string()]);
        } else if line.starts_with(char::is_whitespace) && current_item.is_some() {
            if let Some(item) = current_item.as_mut() {
                item.push(stripped.to_string());
            }
        } else {
            flush_item(&current, &mut current_items, &mut current_item);
        }
    }
    flush_item(&current, &mut current_items, &mut current_item);
    if let Some(prev) = current {
        entries.insert(
            prev,
            Value::Array(current_items.into_iter().map(Value::String).collect()),
        );
    }
    entries
}

/// system_router.build_changelog_cache: one `git log` for every commit
/// between the oldest and newest release tag, then the CHANGELOG.md overlay.
async fn build_changelog_cache(state: &AppState) {
    let root = state.version.repo_root().to_path_buf();
    // Best-effort fetch (up to ~10 s); offline failures keep local tags.
    // The explicit main refspec keeps origin/main fresh alongside the
    // tags: `git fetch --tags` alone never advances origin/main, and the
    // stable-channel pointer is read from that ref (Python parity).
    run_git(
        &root,
        &[
            "fetch",
            "--tags",
            "--quiet",
            "origin",
            "+refs/heads/main:refs/remotes/origin/main",
        ],
        10,
    )
    .await;
    let tags_out = run_git(&root, &["tag", "--sort=-version:refname"], 5).await;
    let tags: Vec<String> = tags_out
        .filter(|o| o.status.success())
        .map(|o| release_tags(&String::from_utf8_lossy(&o.stdout)))
        .unwrap_or_default();
    let current_version = state.version.get();
    if tags.len() < 2 {
        let mut cache = CHANGELOG_CACHE.lock().expect("changelog cache poisoned");
        *cache = ChangelogCache {
            // Channel-capped like Python's build_changelog_cache: only
            // the offer is capped; the version list below is not.
            latest_tag: if tags.is_empty() {
                None
            } else {
                Some(state.version.effective_latest_tag(&tags, &current_version))
            },
            versions: Vec::new(),
        };
        return;
    }
    let mut versions: Vec<Value> = Vec::new();
    let oldest = tags[tags.len() - 1].clone();
    let newest = tags[0].clone();
    let range = format!("{oldest}..{newest}");
    let log_out = run_git(
        &root,
        &[
            "log",
            "--format=%D|%ai|%s",
            &range,
            "--decorate=short",
            "--decorate-refs=refs/tags/",
        ],
        30,
    )
    .await;
    if let Some(out) = log_out
        && out.status.success()
        && !out.stdout.is_empty()
    {
        let text = String::from_utf8_lossy(&out.stdout).into_owned();
        let tag_set: std::collections::HashSet<&str> = tags.iter().map(String::as_str).collect();
        let mut tag_idx = 0usize;
        let mut current_tag: Option<String> = None;
        let mut current_date = String::new();
        let mut current_commits: Vec<String> = Vec::new();
        let mut seen = std::collections::HashSet::new();
        let mut done = false;
        for line in text.lines() {
            if done {
                break;
            }
            let mut parts = line.splitn(3, '|');
            let (Some(decoration), Some(date_str), Some(subject)) =
                (parts.next(), parts.next(), parts.next())
            else {
                continue;
            };
            let decoration = decoration.trim();
            let subject = subject.trim().to_string();
            let mut found: Option<&str> = None;
            if !decoration.is_empty() {
                for deco in decoration.split(',') {
                    let deco = deco.trim().strip_prefix("tag: ").unwrap_or(deco.trim());
                    if tag_set.contains(deco) {
                        found = Some(deco);
                        break;
                    }
                }
            }
            if let Some(tag) = found
                && Some(tag) == tags.get(tag_idx).map(String::as_str)
            {
                if let Some(tag) = current_tag.take() {
                    versions.push(json!({
                        "version": tag,
                        "date": current_date,
                        "commits": current_commits,
                        "is_installed": tag == current_version,
                    }));
                }
                current_tag = Some(tag.to_string());
                current_date = date_str.trim().chars().take(16).collect();
                current_commits = Vec::new();
                seen.clear();
                tag_idx += 1;
                if !subject.is_empty() && !seen.contains(&subject) && !is_merge(&subject) {
                    seen.insert(subject.clone());
                    current_commits.push(subject);
                }
                if tag_idx >= tags.len() {
                    done = true;
                }
            } else {
                if subject.is_empty() || is_merge(&subject) || seen.contains(&subject) {
                    continue;
                }
                seen.insert(subject.clone());
                current_commits.push(subject);
            }
        }
        if let Some(tag) = current_tag {
            versions.push(json!({
                "version": tag,
                "date": current_date,
                "commits": current_commits,
                "is_installed": tag == current_version,
            }));
        }
    } else {
        // Fallback: versions with empty commits when the log call fails.
        for tag in tags.iter().take(tags.len().saturating_sub(1)) {
            versions.push(json!({
                "version": tag,
                "date": "",
                "commits": [],
                "is_installed": *tag == current_version,
            }));
        }
    }
    // Prefer CHANGELOG.md entries over raw git subjects for versions present
    // in the changelog file (same overlay as Python).
    if let Ok(text) = std::fs::read_to_string(root.join("CHANGELOG.md")) {
        let notes = parse_changelog_markdown(&text);
        for v in &mut versions {
            if let Some(name) = v.get("version").and_then(Value::as_str)
                && let Some(note) = notes.get(name)
            {
                v["commits"] = note.clone();
            }
        }
    }
    let mut cache = CHANGELOG_CACHE.lock().expect("changelog cache poisoned");
    *cache = ChangelogCache {
        latest_tag: Some(state.version.effective_latest_tag(&tags, &current_version)),
        versions,
    };
}

/// GET /api/changelog (auth required)
async fn get_changelog(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let _ = user;
    let mut p = Params::new(query.as_deref());
    let limit = p.query_int("limit", 20, Some(1), Some(100));
    let offset = p.query_int("offset", 0, Some(0), None);
    let refresh = p.query_bool("refresh", false);
    p.finish()?;

    let needs_rebuild = {
        let cache = CHANGELOG_CACHE.lock().expect("changelog cache poisoned");
        cache.versions.is_empty() || refresh
    };
    if !needs_rebuild {
        let actual_latest = state.version.latest_release_tag();
        let cached_latest = CHANGELOG_CACHE
            .lock()
            .expect("changelog cache poisoned")
            .latest_tag
            .clone();
        if Some(actual_latest.as_str()) != cached_latest.as_deref() {
            build_changelog_cache(&state).await;
        }
    } else {
        build_changelog_cache(&state).await;
    }

    let current_version = state.version.get();
    let (latest_tag, all_versions) = {
        let cache = CHANGELOG_CACHE.lock().expect("changelog cache poisoned");
        (cache.latest_tag.clone(), cache.versions.clone())
    };
    let total_versions = all_versions.len();
    if total_versions == 0 {
        return Ok(Json(json!({
            "current_version": current_version,
            "latest_version": latest_tag.unwrap_or_else(|| current_version.clone()),
            "versions": [],
            "total_versions": 0,
            "has_more": false,
        })));
    }
    let start = offset as usize;
    let end = (offset as usize + limit as usize).min(total_versions);
    let mut paginated: Vec<Value> = all_versions.get(start..end).unwrap_or(&[]).to_vec();
    for v in &mut paginated {
        v["is_installed"] =
            Value::Bool(v.get("version").and_then(Value::as_str) == Some(current_version.as_str()));
    }
    let latest = latest_tag.unwrap_or_else(|| current_version.clone());
    Ok(Json(json!({
        "current_version": current_version,
        "latest_version": latest.clone(),
        "update_available": state.version.is_update_available(&current_version, &latest),
        "versions": paginated,
        "total_versions": total_versions,
        "has_more": end < total_versions,
    })))
}

// ---------------------------------------------------------------------------
// Brand image (public static file with traversal protection)
// ---------------------------------------------------------------------------

/// GET /api/brand/images/{filename} (public: needed for the login page)
async fn get_brand_image(
    State(state): State<AppState>,
    Path(filename): Path<String>,
    headers: HeaderMap,
) -> ApiResult<Response> {
    if !crate::brand::is_safe_filename(&filename) {
        return Err(ApiError::bad_request("Invalid filename"));
    }
    let image = match state.brand_assets.image(&filename).await {
        Ok(Some(image)) => image,
        Ok(None) => return Err(ApiError::not_found("Image not found")),
        Err(error) => {
            tracing::warn!("Brand image storage unavailable: {error}");
            return Err(ApiError::service_unavailable(
                "Brand image storage is unavailable",
            ));
        }
    };
    let etag = format!("\"{:x}\"", Sha256::digest(&image.bytes));
    let cache_control = "private, max-age=300";
    if if_none_match(&headers, &etag) {
        return Response::builder()
            .status(StatusCode::NOT_MODIFIED)
            .header(header::ETAG, etag)
            .header(header::CACHE_CONTROL, cache_control)
            .body(axum::body::Body::empty())
            .map_err(ApiError::internal);
    }
    Response::builder()
        .status(StatusCode::OK)
        .header(header::CONTENT_TYPE, image.content_type)
        .header(header::CACHE_CONTROL, cache_control)
        .header(header::ETAG, etag)
        .body(axum::body::Body::from(image.bytes))
        .map_err(ApiError::internal)
}

fn if_none_match(headers: &HeaderMap, etag: &str) -> bool {
    headers
        .get(header::IF_NONE_MATCH)
        .and_then(|value| value.to_str().ok())
        .is_some_and(|value| {
            value.split(',').any(|candidate| {
                let candidate = candidate.trim();
                candidate == "*" || candidate == etag || candidate.strip_prefix("W/") == Some(etag)
            })
        })
}

// ---------------------------------------------------------------------------
// Account value snapshots (pure-SQL readers)
// ---------------------------------------------------------------------------

/// Multi-user access filter on alias `a` (accounts.rs convention, with the
/// same active-membership expiry rule as Python's
/// `accessible_accounts_filter`).
fn accessible_filter(p: &str) -> String {
    format!(
        "(a.user_id = {p} OR a.id IN ( \
         SELECT m.account_id FROM auth.account_memberships m WHERE m.user_id = {p} \
         AND (m.expires_at IS NULL OR m.expires_at > (now() AT TIME ZONE 'utc'))))"
    )
}

/// Saturating i64 -> account id (Python ints are unbounded; a too-large id
/// simply matches no row and 404s).
fn id32(raw: Option<i64>) -> i32 {
    raw.map(|n| n.clamp(i32::MIN as i64, i32::MAX as i64) as i32)
        .unwrap_or(0)
}

/// account_value_router._resolve_snapshot_user_id: snapshots are stored with
/// the account OWNER's user_id; members resolve through the owner account.
async fn resolve_snapshot_user_id(
    db: &sqlx::PgPool,
    user_id: i32,
    account_id: Option<i64>,
) -> ApiResult<i32> {
    let Some(aid) = account_id else {
        return Ok(user_id);
    };
    let aid = id32(Some(aid));
    let owner: Option<(i32,)> = sqlx::query_as(&format!(
        "SELECT a.user_id FROM trading.accounts a WHERE a.id = $1 AND {}",
        accessible_filter("$2")
    ))
    .bind(aid)
    .bind(user_id)
    .fetch_optional(db)
    .await?;
    match owner {
        Some((uid,)) => Ok(uid),
        None => Err(ApiError::not_found(format!(
            "Account {aid} not found or not accessible"
        ))),
    }
}

#[derive(sqlx::FromRow)]
struct SnapshotRow {
    snapshot_date: NaiveDateTime,
    total_btc: f64,
    total_usd: f64,
    usd_portion: Option<f64>,
    btc_portion: Option<f64>,
}

fn snapshot_json(r: &SnapshotRow) -> Value {
    json!({
        "date": r.snapshot_date.format("%Y-%m-%d").to_string(),
        "timestamp": isoformat(&r.snapshot_date),
        "total_value_btc": r.total_btc,
        "total_value_usd": r.total_usd,
        "usd_portion_usd": r.usd_portion,
        "btc_portion_btc": r.btc_portion,
    })
}

/// Append-only snapshot vintages (trade-hold Phase 0): a day can hold
/// several captures per account; only the latest capture (max id) per
/// (account_id, snapshot_date) counts. Mirrors the Python max(id) reads
/// in `account_snapshot_service` — without it these reads double-count
/// a re-captured day.
///
/// The fragments are scoped to the same user/account/date window the
/// outer query already restricts to: an unscoped GROUP BY over the
/// whole table seq-scans every account's history on each narrow read
/// (measured 2026-12-20: 584,400 rows -> 696 ms unscoped vs ~1.6 ms
/// scoped, buffers 15,880 vs 13; see reports.rs for the full note).
/// Binds: _FOR_ACCOUNT $1 user, $2 account, $3 cutoff; _SINCE $1 user,
/// $2 cutoff; _FOR_USER $1 user.
const LATEST_CAPTURE_IDS_FOR_ACCOUNT: &str = "SELECT MAX(id) FROM reporting.account_value_snapshots \
    WHERE user_id = $1 AND account_id = $2 AND snapshot_date >= $3 \
    GROUP BY account_id, snapshot_date";
const LATEST_CAPTURE_IDS_SINCE: &str = "SELECT MAX(id) FROM reporting.account_value_snapshots \
    WHERE user_id = $1 AND snapshot_date >= $2 \
    GROUP BY account_id, snapshot_date";
const LATEST_CAPTURE_IDS_FOR_USER: &str = "SELECT MAX(id) FROM reporting.account_value_snapshots \
    WHERE user_id = $1 \
    GROUP BY account_id, snapshot_date";

/// GET /api/account-value/history
async fn get_account_value_history(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let days = p.query_int("days", 365, Some(1), Some(1825));
    let include_paper = p.query_bool("include_paper_trading", false);
    let account_id = p.query_opt_int("account_id");
    p.finish()?;

    let snapshot_user = resolve_snapshot_user_id(&state.db, user.user.id, account_id).await?;
    let cutoff = utcnow() - chrono::Duration::days(days);
    let rows: Vec<SnapshotRow> = if let Some(aid) = account_id {
        sqlx::query_as(&format!(
            "SELECT snapshot_date, total_value_btc AS total_btc, total_value_usd AS total_usd, \
             usd_portion_usd AS usd_portion, btc_portion_btc AS btc_portion \
             FROM reporting.account_value_snapshots \
             WHERE user_id = $1 AND account_id = $2 AND snapshot_date >= $3 \
             AND id IN ({LATEST_CAPTURE_IDS_FOR_ACCOUNT}) \
             ORDER BY snapshot_date"
        ))
        .bind(snapshot_user)
        .bind(id32(Some(aid)))
        .bind(cutoff)
        .fetch_all(&state.db)
        .await?
    } else {
        let mut sql = format!(
            "SELECT s.snapshot_date, sum(s.total_value_btc) AS total_btc, \
             sum(s.total_value_usd) AS total_usd, sum(s.usd_portion_usd) AS usd_portion, \
             sum(s.btc_portion_btc) AS btc_portion \
             FROM reporting.account_value_snapshots s \
             JOIN trading.accounts a ON s.account_id = a.id \
             WHERE s.user_id = $1 AND s.snapshot_date >= $2 \
             AND s.id IN ({LATEST_CAPTURE_IDS_SINCE})"
        );
        if !include_paper {
            sql.push_str(" AND a.is_paper_trading IS FALSE");
        }
        sql.push_str(" GROUP BY s.snapshot_date ORDER BY s.snapshot_date");
        sqlx::query_as(&sql)
            .bind(snapshot_user)
            .bind(cutoff)
            .fetch_all(&state.db)
            .await?
    };
    Ok(Json(Value::Array(rows.iter().map(snapshot_json).collect())))
}

/// GET /api/account-value/latest
async fn get_latest_snapshot(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let include_paper = p.query_bool("include_paper_trading", false);
    p.finish()?;

    let mut sql = format!(
        "SELECT s.snapshot_date, sum(s.total_value_btc) AS total_btc, \
         sum(s.total_value_usd) AS total_usd, NULL::float8 AS usd_portion, \
         NULL::float8 AS btc_portion \
         FROM reporting.account_value_snapshots s \
         JOIN trading.accounts a ON s.account_id = a.id \
         WHERE s.user_id = $1 \
         AND s.id IN ({LATEST_CAPTURE_IDS_FOR_USER})"
    );
    if !include_paper {
        sql.push_str(" AND a.is_paper_trading IS FALSE");
    }
    sql.push_str(" GROUP BY s.snapshot_date ORDER BY s.snapshot_date DESC LIMIT 1");
    let row: Option<SnapshotRow> = sqlx::query_as(&sql)
        .bind(user.user.id)
        .fetch_optional(&state.db)
        .await?;
    match row {
        None => Ok(Json(json!({}))),
        Some(r) => Ok(Json(json!({
            "date": r.snapshot_date.format("%Y-%m-%d").to_string(),
            "timestamp": isoformat(&r.snapshot_date),
            "total_value_btc": r.total_btc,
            "total_value_usd": r.total_usd,
        }))),
    }
}

#[derive(sqlx::FromRow)]
struct ActivityRow {
    date: String,
    line: String,
    category: String,
    amount: Option<f64>,
    count: Option<i64>,
}

/// GET /api/account-value/activity
async fn get_daily_activity(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let days = p.query_int("days", 365, Some(1), Some(1825));
    let include_paper = p.query_bool("include_paper_trading", false);
    let account_id = p.query_opt_int("account_id");
    p.finish()?;

    let uid = resolve_snapshot_user_id(&state.db, user.user.id, account_id).await?;
    let aid = account_id.map(|v| id32(Some(v)));
    let mut cutoff = utcnow() - chrono::Duration::days(days);

    // Bound activity to when tracking started (earliest in-scope snapshot);
    // without this a post-reset chart surfaces pre-reset history.
    let mut snap_sql = String::from(
        "SELECT min(s.snapshot_date) FROM reporting.account_value_snapshots s \
         WHERE s.user_id = $1",
    );
    if aid.is_some() {
        snap_sql.push_str(" AND s.account_id = $2");
    }
    if !include_paper {
        snap_sql.push_str(
            " AND s.account_id IN (SELECT a.id FROM trading.accounts a \
             WHERE a.user_id = $1 AND a.is_paper_trading IS FALSE)",
        );
    }
    let tracking_start: Option<NaiveDateTime> = if let Some(a) = aid {
        sqlx::query_scalar(&snap_sql)
            .bind(uid)
            .bind(a)
            .fetch_optional(&state.db)
            .await?
            .flatten()
    } else {
        sqlx::query_scalar(&snap_sql)
            .bind(uid)
            .fetch_optional(&state.db)
            .await?
            .flatten()
    };
    if tracking_start.is_some_and(|t| t > cutoff) {
        cutoff = tracking_start.expect("checked");
    }

    // Closed positions grouped by (date, line, category); a BTC quote means
    // the pair ends in "-BTC", wins key off profit_usd, micro-trades (<0.01)
    // are skipped. Dates truncate via substr(cast(ts AS text), 1, 10), which
    // emits ISO date-first text on both SQLite (dev) and Postgres (prod).
    let mut pos_sql = String::from(
        "SELECT substr(cast(closed_at AS text), 1, 10) AS date, \
         CASE WHEN product_id LIKE '%-BTC' THEN 'btc' ELSE 'usd' END AS line, \
         CASE WHEN profit_usd > 0 THEN 'trade_win' ELSE 'trade_loss' END AS category, \
         sum(CASE WHEN product_id LIKE '%-BTC' THEN coalesce(profit_quote, 0.0) \
         ELSE coalesce(profit_usd, 0.0) END) AS amount, count(*) AS count \
         FROM trading.positions WHERE user_id = $1 AND status = 'closed' AND closed_at >= $2",
    );
    if aid.is_some() {
        pos_sql.push_str(" AND account_id = $3");
    }
    if !include_paper {
        pos_sql.push_str(
            " AND account_id IN (SELECT a.id FROM trading.accounts a \
             WHERE a.user_id = $1 AND a.is_paper_trading IS FALSE)",
        );
    }
    pos_sql.push_str(
        " AND abs(coalesce(profit_usd, 0.0)) >= 0.01 \
         GROUP BY substr(cast(closed_at AS text), 1, 10), line, category",
    );
    let pos_rows: Vec<ActivityRow> = if let Some(a) = aid {
        sqlx::query_as(&pos_sql)
            .bind(uid)
            .bind(cutoff)
            .bind(a)
            .fetch_all(&state.db)
            .await?
    } else {
        sqlx::query_as(&pos_sql)
            .bind(uid)
            .bind(cutoff)
            .fetch_all(&state.db)
            .await?
    };

    // Transfers grouped the same way; BTC line only for BTC currency that is
    // not a card spend, micro-transfers (<$1) skipped.
    let mut xfer_sql = String::from(
        "SELECT substr(cast(occurred_at AS text), 1, 10) AS date, \
         CASE WHEN upper(currency) = 'BTC' AND coalesce(original_type, '') <> 'cardspend' \
         THEN 'btc' ELSE 'usd' END AS line, transfer_type AS category, \
         sum(CASE WHEN upper(currency) = 'BTC' AND coalesce(original_type, '') <> 'cardspend' \
         THEN coalesce(amount, 0.0) ELSE coalesce(amount_usd, 0.0) END) AS amount, \
         count(*) AS count \
         FROM reporting.account_transfers WHERE user_id = $1 AND occurred_at >= $2",
    );
    if aid.is_some() {
        xfer_sql.push_str(" AND account_id = $3");
    }
    xfer_sql.push_str(
        " AND coalesce(amount_usd, 0.0) >= 1.0 \
         GROUP BY substr(cast(occurred_at AS text), 1, 10), line, transfer_type",
    );
    let xfer_rows: Vec<ActivityRow> = if let Some(a) = aid {
        sqlx::query_as(&xfer_sql)
            .bind(uid)
            .bind(cutoff)
            .bind(a)
            .fetch_all(&state.db)
            .await?
    } else {
        sqlx::query_as(&xfer_sql)
            .bind(uid)
            .bind(cutoff)
            .fetch_all(&state.db)
            .await?
    };

    // Positions and transfers use disjoint categories, so grouped rows never
    // share a (date, line, category) key and concatenate; 8 dp for BTC lines.
    let mut out: Vec<Value> = pos_rows
        .iter()
        .chain(xfer_rows.iter())
        .map(|r| {
            let amount = r.amount.unwrap_or(0.0);
            json!({
                "date": r.date,
                "line": r.line,
                "category": r.category,
                "amount": py_round(amount, if r.line == "btc" { 8 } else { 2 }),
                "count": r.count.unwrap_or(0),
            })
        })
        .collect();
    out.sort_by(|a, b| a["date"].as_str().cmp(&b["date"].as_str()));
    Ok(Json(Value::Array(out)))
}

// ---------------------------------------------------------------------------
// Transfers (deposit/withdrawal tracking)
// ---------------------------------------------------------------------------

#[derive(sqlx::FromRow)]
struct TransferRow {
    id: i32,
    account_id: i32,
    transfer_type: String,
    amount: f64,
    currency: String,
    amount_usd: Option<f64>,
    occurred_at: Option<NaiveDateTime>,
    source: Option<String>,
    created_at: Option<NaiveDateTime>,
}

fn transfer_json(t: &TransferRow) -> Value {
    json!({
        "id": t.id,
        "account_id": t.account_id,
        "transfer_type": t.transfer_type,
        "amount": t.amount,
        "currency": t.currency,
        "amount_usd": t.amount_usd,
        "occurred_at": t.occurred_at.as_ref().map(isoformat),
        "source": t.source,
        "created_at": t.created_at.as_ref().map(isoformat),
    })
}

/// GET /api/transfers
async fn list_transfers(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let start_raw = p.query_opt_str("start");
    let end_raw = p.query_opt_str("end");
    let account_id = p.query_opt_int("account_id");
    let limit = p.query_int("limit", 100, Some(1), Some(500));
    let offset = p.query_int("offset", 0, Some(0), None);
    p.finish()?;

    let mut start = None;
    if let Some(raw) = start_raw {
        match parse_py_datetime(&raw) {
            Ok(dt) => start = Some(dt),
            Err(_) => return Err(ApiError::bad_request("Invalid start date")),
        }
    }
    let mut end = None;
    if let Some(raw) = end_raw {
        match parse_py_datetime(&raw) {
            Ok(dt) => end = Some(dt),
            Err(_) => return Err(ApiError::bad_request("Invalid end date")),
        }
    }
    // `if account_id:` — 0 pins nothing.
    let pin = account_id.map(|v| id32(Some(v))).filter(|a| *a != 0);

    let acc_ids = accessible_account_ids(&state.db, user.user.id).await?;
    let mut conds = vec!["(t.user_id = $1 OR t.account_id = ANY($2))".to_string()];
    let mut idx = 3i32;
    if pin.is_some() {
        conds.push(format!("t.account_id = ${idx}"));
        idx += 1;
    }
    if start.is_some() {
        conds.push(format!("t.occurred_at >= ${idx}"));
        idx += 1;
    }
    if end.is_some() {
        conds.push(format!("t.occurred_at <= ${idx}"));
        idx += 1;
    }
    let where_sql = conds.join(" AND ");

    let total: i64 = {
        let count_sql =
            format!("SELECT count(t.id) FROM reporting.account_transfers t WHERE {where_sql}");
        let mut q = sqlx::query_scalar::<_, i64>(&count_sql)
            .bind(user.user.id)
            .bind(&acc_ids);
        if let Some(a) = pin {
            q = q.bind(a);
        }
        if let Some(s) = start {
            q = q.bind(s);
        }
        if let Some(e) = end {
            q = q.bind(e);
        }
        q.fetch_one(&state.db).await?
    };
    let rows: Vec<TransferRow> = {
        let mut sql = format!(
            "SELECT id, account_id, transfer_type, amount, currency, amount_usd, \
             occurred_at, source, created_at FROM reporting.account_transfers t \
             WHERE {where_sql} ORDER BY t.occurred_at DESC"
        );
        sql.push_str(&format!(" LIMIT ${idx}"));
        sql.push_str(&format!(" OFFSET ${}", idx + 1));
        let mut q = sqlx::query_as::<_, TransferRow>(&sql)
            .bind(user.user.id)
            .bind(&acc_ids);
        if let Some(a) = pin {
            q = q.bind(a);
        }
        if let Some(s) = start {
            q = q.bind(s);
        }
        if let Some(e) = end {
            q = q.bind(e);
        }
        q.bind(limit).bind(offset).fetch_all(&state.db).await?
    };
    Ok(Json(json!({
        "total": total,
        "transfers": rows.iter().map(transfer_json).collect::<Vec<_>>(),
    })))
}

/// Required `transfer_type`: plain string plus the
/// `^(deposit|withdrawal)$` pattern (ManualTransferCreate).
fn req_transfer_type(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
) -> Option<String> {
    const PATTERN: &str = "^(deposit|withdrawal)$";
    match obj.get("transfer_type") {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", "transfer_type"],
                "msg": "Field required", "input": whole}));
            None
        }
        Some(Value::String(s)) => {
            if s == "deposit" || s == "withdrawal" {
                Some(s.clone())
            } else {
                errors.push(json!({"type": "string_pattern_mismatch",
                    "loc": ["body", "transfer_type"],
                    "msg": format!("String should match pattern '{PATTERN}'"),
                    "input": s, "ctx": {"pattern": PATTERN}}));
                None
            }
        }
        Some(v) => {
            errors.push(
                json!({"type": "string_type", "loc": ["body", "transfer_type"],
                "msg": "Input should be a valid string", "input": v}),
            );
            None
        }
    }
}

/// Required string with character-length bounds (ManualTransferCreate.currency).
fn req_bounded_str(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
    min_length: usize,
    max_length: usize,
) -> Option<String> {
    match obj.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name],
                "msg": "Field required", "input": whole}));
            None
        }
        Some(Value::String(s)) => {
            let len = s.chars().count();
            if len < min_length {
                errors.push(json!({"type": "string_too_short", "loc": ["body", name],
                    "msg": format!("String should have at least {min_length} character"),
                    "input": s, "ctx": {"min_length": min_length}}));
                return None;
            }
            if len > max_length {
                errors.push(json!({"type": "string_too_long", "loc": ["body", name],
                    "msg": format!("String should have at most {max_length} characters"),
                    "input": s, "ctx": {"max_length": max_length}}));
                return None;
            }
            Some(s.clone())
        }
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    }
}

/// Required float with an exclusive lower bound (ManualTransferCreate.amount:
/// `gt=0` renders `{"gt": 0.0}` in ctx, `"greater than 0"` in msg).
fn req_float_gt(errors: &mut Errors, obj: &Map<String, Value>, name: &str, gt: f64) -> Option<f64> {
    let v = obj.get(name)?;
    let f = match jbody::parse_lax_float(v) {
        Err("float_type") => {
            errors.push(json!({"type": "float_type", "loc": ["body", name],
                "msg": "Input should be a valid number", "input": v}));
            return None;
        }
        Err(_) => {
            errors.push(json!({"type": "float_parsing", "loc": ["body", name],
                "msg": "Input should be a valid number, unable to parse string as a number",
                "input": v}));
            return None;
        }
        Ok(f) => f,
    };
    if f <= gt {
        errors.push(json!({"type": "greater_than", "loc": ["body", name],
            "msg": format!("Input should be greater than {}", gt as i64),
            "input": v, "ctx": {"gt": gt}}));
        return None;
    }
    Some(f)
}

/// Optional float with an inclusive lower bound (amount_usd: `ge=0`).
fn opt_float_ge(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    ge: f64,
) -> Option<Option<f64>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(v) => {
            let f = match jbody::parse_lax_float(v) {
                Err("float_type") => {
                    errors.push(json!({"type": "float_type", "loc": ["body", name],
                        "msg": "Input should be a valid number", "input": v}));
                    return None;
                }
                Err(_) => {
                    errors.push(json!({"type": "float_parsing", "loc": ["body", name],
                        "msg": "Input should be a valid number, unable to parse string as a number",
                        "input": v}));
                    return None;
                }
                Ok(f) => f,
            };
            if f < ge {
                errors.push(json!({"type": "greater_than_equal", "loc": ["body", name],
                    "msg": format!("Input should be greater than or equal to {}", ge as i64),
                    "input": v, "ctx": {"ge": ge}}));
                return None;
            }
            Some(Some(f))
        }
    }
}

/// Required datetime (ManualTransferCreate.occurred_at): pydantic accepts
/// Unix timestamps as well as ISO strings.
fn req_datetime(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
) -> Option<NaiveDateTime> {
    let v = match obj.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name],
                "msg": "Field required", "input": whole}));
            return None;
        }
        Some(v) => v,
    };
    match v {
        Value::String(s) => match parse_py_datetime(s) {
            Ok(dt) => Some(dt),
            Err(e) => {
                errors.push(json!({"type": "datetime_from_date_parsing",
                    "loc": ["body", name],
                    "msg": format!("Input should be a valid datetime or date, {e}"),
                    "input": s, "ctx": {"error": e}}));
                None
            }
        },
        // Numbers parse as Unix timestamps; like every tz-aware input they are
        // stored as naive UTC (Python normalizes with `NaiveUtcDatetime`).
        // Numbers beyond the year 0000..9999 range also 422 in both backends,
        // but pydantic's message differs (not mirrored; no client sends them).
        Value::Number(n) => match parse_py_datetime(&n.to_string()) {
            Ok(dt) => Some(dt),
            Err(e) => {
                errors.push(json!({"type": "datetime_from_date_parsing",
                    "loc": ["body", name],
                    "msg": format!("Input should be a valid datetime or date, {e}"),
                    "input": v, "ctx": {"error": e}}));
                None
            }
        },
        // null, bool, array, object: pydantic's datetime_type (bool is NOT an
        // int here, probed on the pinned pydantic).
        _ => {
            errors.push(json!({"type": "datetime_type", "loc": ["body", name],
                "msg": "Input should be a valid datetime", "input": v}));
            None
        }
    }
}

/// POST /api/transfers (manual entry; `orders:write`; the account must be
/// OWNED, not merely shared — members get the same 404 as strangers).
async fn create_manual_transfer(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    // The permission dependency solves before body validation (probed): a
    // caller without orders:write gets 403 even for a garbage body.
    require_permission(&user, ORDERS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    // A missing/unparseable body short-circuits to its single error —
    // FastAPI never validates fields against it.
    let Some(ref o) = obj else {
        return match errors.finish() {
            Err(e) => Err(e),
            Ok(()) => Err(ApiError::internal("body error")),
        };
    };
    let account_id = jbody::req_int(&mut errors, o, o, "account_id", None, None);
    let transfer_type = req_transfer_type(&mut errors, o, o);
    let amount = if o.get("amount").is_none() {
        errors.push(json!({"type": "missing", "loc": ["body", "amount"],
            "msg": "Field required", "input": o}));
        None
    } else {
        req_float_gt(&mut errors, o, "amount", 0.0)
    };
    let currency = req_bounded_str(&mut errors, o, o, "currency", 1, 10);
    let amount_usd = opt_float_ge(&mut errors, o, "amount_usd", 0.0);
    let occurred_at = req_datetime(&mut errors, o, o, "occurred_at");
    errors.finish()?;
    let (account_id, transfer_type, amount, currency, occurred_at) = (
        account_id.expect("validated"),
        transfer_type.expect("validated"),
        amount.expect("validated"),
        currency.expect("validated"),
        occurred_at.expect("validated"),
    );
    let amount_usd = amount_usd.expect("validated");

    // Out-of-i32 ids 500 at the integer-column bind (asyncpg int4 overflow in
    // Python) — never saturate (reports.rs `i32col` convention).
    let account_id =
        i32::try_from(account_id).map_err(|_| ApiError::internal("integer out of range"))?;
    let owned: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM trading.accounts WHERE id = $1 AND user_id = $2")
            .bind(account_id)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    if owned.is_none() {
        return Err(ApiError::not_found("Account not found"));
    }
    let now = utcnow();
    let row: TransferRow = sqlx::query_as(
        "INSERT INTO reporting.account_transfers \
         (user_id, account_id, transfer_type, amount, currency, amount_usd, occurred_at, source, created_at) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, 'manual', $8) \
         RETURNING id, account_id, transfer_type, amount, currency, amount_usd, \
         occurred_at, source, created_at",
    )
    .bind(user.user.id)
    .bind(account_id)
    .bind(&transfer_type)
    .bind(amount)
    .bind(&currency)
    .bind(amount_usd)
    .bind(occurred_at)
    .bind(now)
    .fetch_one(&state.db)
    .await?;
    Ok(Json(transfer_json(&row)))
}

/// DELETE /api/transfers/{transfer_id} (`orders:write`; user-scoped)
async fn delete_transfer(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    // The permission dependency solves before the path id is validated and
    // before the 404 (probed): no orders:write is a 403 for any id.
    require_permission(&user, ORDERS_WRITE)?;
    let mut p = Params::new(None);
    let id = p.path_int("transfer_id", &raw_id);
    p.finish()?;
    // Out-of-i32 ids 500 at the integer-column bind (asyncpg int4 overflow in
    // Python) — never saturate (reports.rs `i32col` convention).
    let tid = i32::try_from(id.expect("validated"))
        .map_err(|_| ApiError::internal("integer out of range"))?;
    let hit: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM reporting.account_transfers WHERE id = $1 AND user_id = $2")
            .bind(tid)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    if hit.is_none() {
        return Err(ApiError::not_found("Transfer not found"));
    }
    // Scoped again on the write (rule 12): the row was just matched on user_id.
    sqlx::query("DELETE FROM reporting.account_transfers WHERE id = $1 AND user_id = $2")
        .bind(tid)
        .bind(user.user.id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({ "detail": "Transfer deleted" })))
}

/// GET /api/transfers/summary
async fn get_transfer_summary(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let start_raw = p.query_opt_str("start");
    let end_raw = p.query_opt_str("end");
    let account_id = p.query_opt_int("account_id");
    p.finish()?;

    let mut start = None;
    if let Some(raw) = start_raw {
        match parse_py_datetime(&raw) {
            Ok(dt) => start = Some(dt),
            Err(_) => return Err(ApiError::bad_request("Invalid start date")),
        }
    }
    let mut end = None;
    if let Some(raw) = end_raw {
        match parse_py_datetime(&raw) {
            Ok(dt) => end = Some(dt),
            Err(_) => return Err(ApiError::bad_request("Invalid end date")),
        }
    }
    let pin = account_id.map(|v| id32(Some(v))).filter(|a| *a != 0);

    let acc_ids = accessible_account_ids(&state.db, user.user.id).await?;
    let mut conds = vec!["(t.user_id = $1 OR t.account_id = ANY($2))".to_string()];
    let mut idx = 3i32;
    if pin.is_some() {
        conds.push(format!("t.account_id = ${idx}"));
        idx += 1;
    }
    if start.is_some() {
        conds.push(format!("t.occurred_at >= ${idx}"));
        idx += 1;
    }
    if end.is_some() {
        conds.push(format!("t.occurred_at <= ${idx}"));
    }
    let where_sql = conds.join(" AND ");
    // One row per transfer_type (SQL aggregation, like Python).
    let agg_sql = format!(
        "SELECT t.transfer_type, coalesce(sum(t.amount_usd), 0.0), count(*) \
         FROM reporting.account_transfers t WHERE {where_sql} GROUP BY t.transfer_type"
    );
    let mut q = sqlx::query_as::<_, (String, Option<f64>, i64)>(&agg_sql)
        .bind(user.user.id)
        .bind(&acc_ids);
    if let Some(a) = pin {
        q = q.bind(a);
    }
    if let Some(s) = start {
        q = q.bind(s);
    }
    if let Some(e) = end {
        q = q.bind(e);
    }
    let rows = q.fetch_all(&state.db).await?;
    let mut deposits = 0.0;
    let mut withdrawals = 0.0;
    let mut deposit_count = 0i64;
    let mut withdrawal_count = 0i64;
    for (kind, total, count) in rows {
        match kind.as_str() {
            "deposit" => {
                deposits = total.unwrap_or(0.0);
                deposit_count = count;
            }
            "withdrawal" => {
                withdrawals = total.unwrap_or(0.0);
                withdrawal_count = count;
            }
            _ => {}
        }
    }
    Ok(Json(json!({
        "net_deposits_usd": py_round(deposits - withdrawals, 2),
        "total_deposits_usd": py_round(deposits, 2),
        "total_withdrawals_usd": py_round(withdrawals, 2),
        "deposit_count": deposit_count,
        "withdrawal_count": withdrawal_count,
    })))
}

/// GET /api/transfers/recent-summary (last 30 days, for the dashboard)
async fn get_recent_summary(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let cutoff = utcnow() - chrono::Duration::days(30);
    let acc_ids = accessible_account_ids(&state.db, user.user.id).await?;
    let rows: Vec<TransferRow> = sqlx::query_as(
        "SELECT id, account_id, transfer_type, amount, currency, amount_usd, \
         occurred_at, source, created_at FROM reporting.account_transfers t \
         WHERE (t.user_id = $1 OR t.account_id = ANY($2)) AND t.occurred_at >= $3 \
         ORDER BY t.occurred_at DESC",
    )
    .bind(user.user.id)
    .bind(&acc_ids)
    .bind(cutoff)
    .fetch_all(&state.db)
    .await?;
    let mut dep = 0.0;
    let mut wd = 0.0;
    let mut dep_count = 0i64;
    let mut wd_count = 0i64;
    for t in &rows {
        match t.transfer_type.as_str() {
            "deposit" => {
                dep += t.amount_usd.unwrap_or(0.0);
                dep_count += 1;
            }
            "withdrawal" => {
                wd += t.amount_usd.unwrap_or(0.0);
                wd_count += 1;
            }
            _ => {}
        }
    }
    // Python's `sum([])` starts from int 0, so an empty window emits `0`.
    let net = if dep_count == 0 && wd_count == 0 {
        json!(0)
    } else {
        json!(py_round(dep - wd, 2))
    };
    Ok(Json(json!({
        "last_30d_net_deposits_usd": net,
        "last_30d_deposit_count": dep_count,
        "last_30d_withdrawal_count": wd_count,
        "transfers": rows.iter().map(|t| json!({
            "occurred_at": t.occurred_at.as_ref().map(isoformat),
            "type": t.transfer_type,
            "amount_usd": t.amount_usd,
            "currency": t.currency,
            "amount": t.amount,
        })).collect::<Vec<_>>(),
    })))
}

// ---------------------------------------------------------------------------
// Paper trading (virtual balances on the user's paper account — never live)
// ---------------------------------------------------------------------------

/// Exact `json.dumps(DEFAULT_PAPER_BALANCES)` text: the parity suite compares
/// the stored TEXT, and Python uses `", "`/`": "` separators.
const DEFAULT_PAPER_BALANCES_TEXT: &str =
    "{\"BTC\": 1.0, \"ETH\": 10.0, \"USD\": 100000.0, \"USDC\": 0.0, \"USDT\": 0.0}";

const PAPER_CURRENCIES: &[&str] = &["BTC", "ETH", "USD", "USDC", "USDT"];

fn default_paper_balances() -> Map<String, Value> {
    serde_json::from_str(DEFAULT_PAPER_BALANCES_TEXT).expect("const balances")
}

/// `json.dumps(balances)`: insertion-ordered keys (serde_json keeps
/// `preserve_order`), `", "`/`": "` separators, Python float repr.
fn dump_balances(m: &Map<String, Value>) -> String {
    let parts: Vec<String> = m
        .iter()
        .map(|(k, v)| {
            let key = serde_json::to_string(k).unwrap_or_else(|_| "\"?\"".to_string());
            let val = match v {
                Value::Number(n) => {
                    if let Some(i) = n.as_i64() {
                        i.to_string()
                    } else if let Some(u) = n.as_u64() {
                        u.to_string()
                    } else {
                        py_repr_float(n.as_f64().unwrap_or(0.0))
                    }
                }
                _ => serde_json::to_string(v).unwrap_or("null".to_string()),
            };
            format!("{key}: {val}")
        })
        .collect();
    format!("{{{}}}", parts.join(", "))
}

struct PaperAccount {
    id: i32,
    name: String,
    paper_balances: Option<String>,
}

/// The caller's OWN paper account (members never see it: `user_id` match).
async fn paper_account(db: &sqlx::PgPool, user_id: i32) -> ApiResult<PaperAccount> {
    let row: Option<(i32, String, Option<String>)> = sqlx::query_as(
        "SELECT id, name, paper_balances FROM trading.accounts \
         WHERE user_id = $1 AND is_paper_trading IS TRUE",
    )
    .bind(user_id)
    .fetch_optional(db)
    .await?;
    match row {
        Some((id, name, paper_balances)) => Ok(PaperAccount {
            id,
            name,
            paper_balances,
        }),
        None => Err(ApiError::not_found("Paper trading account not found")),
    }
}

/// GET /api/paper-trading/balance (a NULL balance row is backfilled with the
/// defaults and SAVED, exactly like Python).
async fn get_paper_balance(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let account = paper_account(&state.db, user.user.id).await?;
    let balances: Map<String, Value> = match account.paper_balances {
        Some(text) => serde_json::from_str(&text).map_err(ApiError::internal)?,
        None => {
            sqlx::query(
                "UPDATE trading.accounts SET paper_balances = $1, updated_at = $2 WHERE id = $3",
            )
            .bind(DEFAULT_PAPER_BALANCES_TEXT)
            .bind(utcnow())
            .bind(account.id)
            .execute(&state.db)
            .await?;
            default_paper_balances()
        }
    };
    Ok(Json(json!({
        "account_id": account.id,
        "account_name": account.name,
        "balances": balances,
        "is_paper_trading": true,
    })))
}

/// Shared deposit/withdraw core (query params, `accounts:write` gate).
async fn paper_mutate(
    state: &AppState,
    user: &CurrentUser,
    query: Option<&str>,
    deposit: bool,
) -> ApiResult<Json<Value>> {
    // The permission dependency solves before query validation (probed:
    // a gated route with a garbage `amount` 403s, never 422s).
    require_permission(user, ACCOUNTS_WRITE)?;
    let mut p = Params::new(query);
    let currency_raw = p.query_req_str("currency", 0, usize::MAX);
    let amount = p.query_req_float("amount");
    p.finish()?;
    let (currency_raw, amount) = (currency_raw.expect("validated"), amount.expect("validated"));

    let verb = if deposit { "Deposit" } else { "Withdrawal" };
    if amount <= 0.0 {
        return Err(ApiError::bad_request(format!(
            "{verb} amount must be positive"
        )));
    }
    let currency = currency_raw.to_uppercase();
    if !PAPER_CURRENCIES.contains(&currency.as_str()) {
        return Err(ApiError::bad_request(format!(
            "Unsupported currency. Supported: {}",
            PAPER_CURRENCIES.join(", ")
        )));
    }
    let account = paper_account(&state.db, user.user.id).await?;
    let mut balances: Map<String, Value> = match account.paper_balances {
        Some(text) => serde_json::from_str(&text).map_err(ApiError::internal)?,
        None => default_paper_balances(),
    };
    let current = balances
        .get(&currency)
        .and_then(Value::as_f64)
        .unwrap_or(0.0);
    let updated = if deposit {
        current + amount
    } else {
        if current < amount {
            return Err(ApiError::bad_request(format!(
                "Insufficient {currency}. Available: {}, Requested: {}",
                py_repr_float(current),
                py_repr_float(amount)
            )));
        }
        current - amount
    };
    balances.insert(currency.clone(), json!(updated));
    sqlx::query("UPDATE trading.accounts SET paper_balances = $1, updated_at = $2 WHERE id = $3")
        .bind(dump_balances(&balances))
        .bind(utcnow())
        .bind(account.id)
        .execute(&state.db)
        .await?;
    let mut out = json!({
        "success": true,
        "currency": currency,
        "new_balance": updated,
        "balances": balances,
    });
    out[if deposit { "deposited" } else { "withdrawn" }] = json!(amount);
    Ok(Json(out))
}

/// POST /api/paper-trading/deposit
async fn deposit_to_paper_account(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    paper_mutate(&state, &user, query.as_deref(), true).await
}

/// POST /api/paper-trading/withdraw
async fn withdraw_from_paper_account(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    paper_mutate(&state, &user, query.as_deref(), false).await
}

/// POST /api/paper-trading/reset (balances to defaults, paper history wiped;
/// strictly scoped to the paper account — live rows are never touched).
async fn reset_paper_account(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ACCOUNTS_WRITE)?;
    let account = paper_account(&state.db, user.user.id).await?;

    let bot_ids: Vec<i32> = sqlx::query_scalar("SELECT id FROM trading.bots WHERE account_id = $1")
        .bind(account.id)
        .fetch_all(&state.db)
        .await?;
    // Mirror the ORM delete order: positions first (cascading to their
    // trades/signals/position-linked pending orders), then the remaining
    // bot-scoped pending orders. The reported pending count covers ALL of
    // the bots' pending orders, including position-linked ones.
    let position_ids: Vec<i32> =
        sqlx::query_scalar("SELECT id FROM trading.positions WHERE account_id = $1")
            .bind(account.id)
            .fetch_all(&state.db)
            .await?;
    let deleted_positions = position_ids.len();
    let deleted_pending: i64 = if bot_ids.is_empty() {
        0
    } else {
        sqlx::query_scalar("SELECT count(*) FROM trading.pending_orders WHERE bot_id = ANY($1)")
            .bind(&bot_ids)
            .fetch_one(&state.db)
            .await?
    };
    if !position_ids.is_empty() {
        sqlx::query("DELETE FROM trading.trades WHERE position_id = ANY($1)")
            .bind(&position_ids)
            .execute(&state.db)
            .await?;
        sqlx::query("DELETE FROM trading.signals WHERE position_id = ANY($1)")
            .bind(&position_ids)
            .execute(&state.db)
            .await?;
        sqlx::query("DELETE FROM trading.pending_orders WHERE position_id = ANY($1)")
            .bind(&position_ids)
            .execute(&state.db)
            .await?;
        sqlx::query("DELETE FROM trading.positions WHERE id = ANY($1)")
            .bind(&position_ids)
            .execute(&state.db)
            .await?;
    }
    if !bot_ids.is_empty() {
        sqlx::query("DELETE FROM trading.pending_orders WHERE bot_id = ANY($1)")
            .bind(&bot_ids)
            .execute(&state.db)
            .await?;
    }
    sqlx::query("UPDATE trading.accounts SET paper_balances = $1, updated_at = $2 WHERE id = $3")
        .bind(DEFAULT_PAPER_BALANCES_TEXT)
        .bind(utcnow())
        .bind(account.id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "success": true,
        "message": "Paper trading account reset to default balances and history wiped",
        "balances": default_paper_balances(),
        "deleted": {
            "positions": deleted_positions,
            "pending_orders": deleted_pending,
        },
    })))
}

// ---------------------------------------------------------------------------
// PropGuard (DB-only safety state; kill stays python-side for its live
// liquidation attempt)
// ---------------------------------------------------------------------------

struct PropAccount {
    id: i32,
    prop_firm: Option<String>,
    daily_limit: Option<f64>,
    total_limit: Option<f64>,
}

type PropAccountRow = (i32, Option<String>, Option<f64>, Option<f64>);

/// Owner-only lookup (membership grants do NOT pass: `_get_prop_account`
/// matches `Account.user_id == user.id`).
async fn prop_account(db: &sqlx::PgPool, account_id: i32, user_id: i32) -> ApiResult<PropAccount> {
    let row: Option<PropAccountRow> = sqlx::query_as(
        "SELECT id, prop_firm, prop_daily_drawdown_pct, prop_total_drawdown_pct \
         FROM trading.accounts WHERE id = $1 AND user_id = $2",
    )
    .bind(account_id)
    .bind(user_id)
    .fetch_optional(db)
    .await?;
    match row {
        None => Err(ApiError::not_found("Account not found")),
        Some((id, prop_firm, daily_limit, total_limit)) => {
            if prop_firm.as_ref().is_none_or(String::is_empty) {
                return Err(ApiError::bad_request("Account is not a prop firm account"));
            }
            Ok(PropAccount {
                id,
                prop_firm,
                daily_limit,
                total_limit,
            })
        }
    }
}

#[derive(sqlx::FromRow)]
struct PropState {
    initial_deposit: f64,
    current_equity: Option<f64>,
    current_equity_timestamp: Option<NaiveDateTime>,
    daily_start_equity: Option<f64>,
    daily_start_timestamp: Option<NaiveDateTime>,
    daily_pnl: Option<f64>,
    total_pnl: Option<f64>,
    is_killed: Option<bool>,
    kill_reason: Option<String>,
    kill_timestamp: Option<NaiveDateTime>,
}

const PROP_STATE_COLS: &str = "initial_deposit, current_equity, current_equity_timestamp, \
     daily_start_equity, daily_start_timestamp, daily_pnl, total_pnl, \
     is_killed, kill_reason, kill_timestamp";

/// GET /api/propguard/{account_id}/status
async fn get_propguard_status(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    p.finish()?;
    let account = prop_account(&state.db, id32(id), user.user.id).await?;

    let st: Option<PropState> = sqlx::query_as(&format!(
        "SELECT {PROP_STATE_COLS} FROM reporting.prop_firm_state WHERE account_id = $1"
    ))
    .bind(account.id)
    .fetch_optional(&state.db)
    .await?;
    let Some(st) = st else {
        return Ok(Json(json!({
            "account_id": account.id,
            "prop_firm": account.prop_firm,
            "status": "not_initialized",
            "message": "PropGuard state not yet created. Will initialize on next monitor cycle.",
        })));
    };
    let initial = st.initial_deposit;
    let equity = st.current_equity.unwrap_or(0.0);
    let mut daily_dd = 0.0;
    if st.daily_start_equity.unwrap_or(0.0) > 0.0 && equity > 0.0 {
        daily_dd = ((st.daily_start_equity.expect("checked") - equity)
            / st.daily_start_equity.expect("checked")
            * 100.0)
            .max(0.0);
    }
    let mut total_dd = 0.0;
    if initial > 0.0 && equity > 0.0 {
        total_dd = ((initial - equity) / initial * 100.0).max(0.0);
    }
    // Python `or`: an explicit 0.0 limit falls back to the firm default.
    let daily_limit = match account.daily_limit {
        Some(v) if v != 0.0 => v,
        _ => 4.5,
    };
    let total_limit = match account.total_limit {
        Some(v) if v != 0.0 => v,
        _ => 9.0,
    };
    Ok(Json(json!({
        "account_id": account.id,
        "prop_firm": account.prop_firm,
        "initial_deposit": st.initial_deposit,
        "current_equity": st.current_equity,
        "current_equity_timestamp": opt_iso(&st.current_equity_timestamp),
        "daily_start_equity": st.daily_start_equity,
        "daily_start_timestamp": opt_iso(&st.daily_start_timestamp),
        "daily_drawdown_pct": py_round(daily_dd, 2),
        "daily_drawdown_limit": daily_limit,
        "total_drawdown_pct": py_round(total_dd, 2),
        "total_drawdown_limit": total_limit,
        "daily_pnl": st.daily_pnl,
        "total_pnl": st.total_pnl,
        "is_killed": st.is_killed,
        "kill_reason": st.kill_reason,
        "kill_timestamp": opt_iso(&st.kill_timestamp),
    })))
}

/// POST /api/propguard/{account_id}/reset
async fn reset_kill_switch(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("account_id", &raw_id);
    p.finish()?;
    prop_account(&state.db, id32(id), user.user.id).await?;
    let aid = id32(id);

    let st: Option<PropState> = sqlx::query_as(&format!(
        "SELECT {PROP_STATE_COLS} FROM reporting.prop_firm_state WHERE account_id = $1"
    ))
    .bind(aid)
    .fetch_optional(&state.db)
    .await?;
    let Some(st) = st else {
        return Err(ApiError::not_found("PropGuard state not found"));
    };
    if !st.is_killed.unwrap_or(false) {
        return Ok(Json(json!({
            "message": "Kill switch is not active",
            "account_id": aid,
        })));
    }
    let old_reason = st.kill_reason.clone();
    // `if state.current_equity:` — None and 0.0 both skip the daily restart.
    if st.current_equity.is_some_and(|e| e != 0.0) {
        sqlx::query(
            "UPDATE reporting.prop_firm_state SET is_killed = false, kill_reason = NULL, \
             kill_timestamp = NULL, daily_start_equity = $1, daily_start_timestamp = $2, \
             daily_pnl = 0.0, updated_at = $3 WHERE account_id = $4",
        )
        .bind(st.current_equity)
        .bind(utcnow())
        .bind(utcnow())
        .bind(aid)
        .execute(&state.db)
        .await?;
    } else {
        sqlx::query(
            "UPDATE reporting.prop_firm_state SET is_killed = false, kill_reason = NULL, \
             kill_timestamp = NULL, updated_at = $1 WHERE account_id = $2",
        )
        .bind(utcnow())
        .bind(aid)
        .execute(&state.db)
        .await?;
    }
    Ok(Json(json!({
        "message": "Kill switch reset successfully",
        "account_id": aid,
        "previous_reason": old_reason,
    })))
}

#[derive(sqlx::FromRow)]
struct PropSnapshot {
    timestamp: Option<NaiveDateTime>,
    equity: f64,
    daily_drawdown_pct: Option<f64>,
    total_drawdown_pct: Option<f64>,
    daily_pnl: Option<f64>,
    is_killed: Option<bool>,
}

/// GET /api/propguard/{account_id}/history
async fn get_propguard_history(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    let hours = p.query_int("hours", 24, Some(1), Some(168));
    p.finish()?;
    prop_account(&state.db, id32(id), user.user.id).await?;
    let aid = id32(id);

    let cutoff = utcnow() - chrono::Duration::hours(hours);
    let rows: Vec<PropSnapshot> = sqlx::query_as(
        "SELECT \"timestamp\", equity, daily_drawdown_pct, total_drawdown_pct, daily_pnl, is_killed \
         FROM reporting.prop_firm_equity_snapshots \
         WHERE account_id = $1 AND \"timestamp\" >= $2 ORDER BY \"timestamp\" ASC",
    )
    .bind(aid)
    .bind(cutoff)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(json!({
        "account_id": aid,
        "hours": hours,
        "count": rows.len(),
        "snapshots": rows.iter().map(|s| json!({
            "timestamp": s.timestamp.as_ref().map(isoformat),
            "equity": s.equity,
            "daily_drawdown_pct": s.daily_drawdown_pct,
            "total_drawdown_pct": s.total_drawdown_pct,
            "daily_pnl": s.daily_pnl,
            "is_killed": s.is_killed,
        })).collect::<Vec<_>>(),
    })))
}

/// GET /api/performance/summary — port of system_router.get_performance_summary.
///
/// Each backend reports its OWN timing rings (this process's middleware and
/// browser-beacon samples); parity asserts shape/keys, never values.
async fn get_performance_summary(_user: crate::auth::Superuser) -> Json<Value> {
    Json(crate::performance::shared().snapshot())
}

/// GET /api/performance/capacity — port of system_router.get_pool_capacity.
///
/// Same document shape as Python; every value is this process's own: the
/// resource plan is computed from this database's max_connections with the
/// same formula, the pool snapshot is the single sqlx pool (`read` is None
/// — Rust runs one pool where Python splits write/read), host counters come
/// from sysinfo instead of psutil.
async fn get_performance_capacity(
    _user: crate::auth::Superuser,
    State(state): State<AppState>,
) -> Json<Value> {
    let size = state.db.size() as i64;
    let idle = state.db.num_idle() as i64;
    let checked_out = size.saturating_sub(idle);
    let capacity = crate::db::DB_POOL_MAX_CONNECTIONS as i64;
    let utilization_pct = (checked_out as f64 / capacity as f64 * 100.0 * 100.0).round() / 100.0;

    let mut sys = sysinfo::System::new();
    sys.refresh_cpu_all();
    sys.refresh_memory();
    let total_memory = sys.total_memory();
    let available_memory = sys.available_memory();
    let load = sysinfo::System::load_average();

    Json(json!({
        "process_role": state.settings.process_role,
        "resource_plan": state.resource_plan.as_json(),
        "host": {
            "cpu": {
                "percent": sys.global_cpu_usage() as f64,
                "count": sys.cpus().len(),
                "load_avg": [load.one, load.five, load.fifteen],
            },
            "memory": {
                "available_mb": (available_memory / 1024 / 1024) as i64,
                "percent": if total_memory == 0 { 0.0 } else {
                    (total_memory - available_memory) as f64 / total_memory as f64 * 100.0
                },
            },
        },
        "write": {
            "label": "write",
            "pool_class": "Pool<Postgres>",
            "size": size,
            "checked_in": idle,
            "checked_out": checked_out,
            "overflow": 0,
            "max_overflow": Value::Null,
            "capacity": capacity,
            "utilization_pct": utilization_pct,
        },
        "read": Value::Null,
    }))
}

/// POST /api/performance/client — port of system_router.record_client_performance.
///
/// Same contract: pydantic field limits 422 (route ≤ 80 chars, timings ≤ 20
/// entries, values numeric); out-of-contract metric NAMES/values are
/// sanitized away by the shared recorder while the call still answers 204.
async fn submit_client_performance(
    user: crate::auth::CurrentUser,
    body: Bytes,
) -> ApiResult<Response> {
    let _ = user;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let Some(ref o) = obj else {
        return match errors.finish() {
            Err(e) => Err(e),
            Ok(()) => Err(ApiError::internal("body error")),
        };
    };
    let route = jbody::req_str_constrained(&mut errors, o, o, "route", None, Some(80), None);
    let timings: Option<Map<String, Value>> = match o.get("timings") {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", "timings"],
                "msg": "Field required", "input": o}));
            None
        }
        Some(Value::Object(map)) => {
            if map.len() > 20 {
                errors.push(json!({"type": "too_long", "loc": ["body", "timings"],
                    "msg": "Data should have at most 20 items", "input": map,
                    "ctx": {"field_type": "Dictionary", "max_length": 20,
                            "actual_length": map.len()}}));
            }
            for (key, value) in map {
                if jbody::parse_lax_float(value).is_err() {
                    errors.push(
                        json!({"type": "float_parsing", "loc": ["body", "timings", key],
                        "msg": "Input should be a valid number, unable to parse value as a number",
                        "input": value}),
                    );
                }
            }
            Some(map.clone())
        }
        Some(other) => {
            errors.push(json!({"type": "dict_type", "loc": ["body", "timings"],
                "msg": "Input should be a valid dictionary", "input": other}));
            None
        }
    };
    errors.finish()?;
    let (route, timings) = (route.expect("validated"), timings.expect("validated"));
    crate::performance::shared().record_client(&route, &timings);
    Ok(Response::builder()
        .status(StatusCode::NO_CONTENT)
        .header(axum::http::header::CONTENT_TYPE, "application/json")
        .body(axum::body::Body::empty())
        .expect("204 response"))
}
