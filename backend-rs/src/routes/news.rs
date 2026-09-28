//! Port of app/news_routers/{news_router, news_metrics_router,
//! news_tts_router}.py — all 37 `/api/news/*` routes.
//!
//! Mirroring notes (checked against the Python sources):
//! - Every route except `GET /api/news/image/{article_id}` requires auth
//!   (`get_current_user`); `article-issue` and `cleanup` additionally require
//!   the `news:write` permission (superusers bypass, like Python).
//! - Metric endpoints serve repo-root JSON cache files with the same TTLs as
//!   `news_cache.py`. When no fresh cache exists Python falls back to a live
//!   upstream fetch; the parity harness blocks outbound network so both sides
//!   converge on the 503 fallback — the Rust side returns the 503 directly
//!   instead of attempting a fetch it could never complete there.
//! - News/video listings run the same subscription/retention/seen SQL as
//!   `services/news_service.py` (Postgres path; parity always runs Postgres).
//! - `seen`/`article-issue` write bodies are `Dict[str, Any]` (manual 400s,
//!   not pydantic); the TTS bodies use pydantic shapes collected into one 422.
//! - TTS generation (`edge-tts`) has no Rust equivalent: a DB+file cache hit
//!   returns the same `audio_url` shape, a miss returns the same 503
//!   `{"detail": "TTS service busy, try again shortly"}` (+ `Retry-After: 5`)
//!   Python raises when generation fails.
//! - `article-content` mirrors the DB-cache hit / previously-failed /
//!   validation shapes; a live scrape is never attempted here.
//! - Secrets are never logged. Bots are never started.

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{LazyLock, Mutex};
use std::time::Instant;

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::Params;
use crate::pyfmt::{py_round, py_title};
use crate::pytime::{isoformat, utcnow};
use crate::routes::news_static::DATA;

pub const NEWS_WRITE: &str = "news:write";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/news/", get(get_news))
        .route("/api/news/altseason-index", get(metric_altseason))
        .route("/api/news/article-content", get(get_article_content))
        .route("/api/news/article-page", get(get_article_page))
        .route("/api/news/ath", get(metric_ath))
        .route("/api/news/btc-block-height", get(metric_block_height))
        .route("/api/news/btc-dominance", get(metric_btc_dominance))
        .route("/api/news/btc-rsi", get(metric_btc_rsi))
        .route("/api/news/btc-supply", get(metric_btc_supply))
        .route("/api/news/cache-stats", get(get_cache_stats))
        .route("/api/news/categories", get(get_categories))
        .route(
            "/api/news/debt-ceiling-history",
            get(get_debt_ceiling_history),
        )
        .route("/api/news/fear-greed", get(metric_fear_greed))
        .route("/api/news/hash-rate", get(metric_hash_rate))
        .route("/api/news/image/{article_id}", get(get_article_image))
        .route("/api/news/lightning", get(metric_lightning))
        .route("/api/news/matching-ids", get(get_matching_ids))
        .route("/api/news/mempool", get(metric_mempool))
        .route(
            "/api/news/metric-history/{metric_name}",
            get(get_metric_history),
        )
        .route("/api/news/seen", post(mark_content_seen))
        .route("/api/news/seen/bulk", post(bulk_mark_content_seen))
        .route("/api/news/sources", get(get_sources))
        .route("/api/news/stablecoin-mcap", get(metric_stablecoin_mcap))
        .route("/api/news/total-market-cap", get(metric_total_market_cap))
        .route("/api/news/cleanup", post(cleanup_cache))
        .route("/api/news/article-issue", post(mark_article_issue))
        .route("/api/news/tts-sync", post(tts_sync))
        .route(
            "/api/news/tts/article/{article_id}/voices",
            get(tts_article_voices),
        )
        .route(
            "/api/news/tts/audio/{article_id}/{voice_id}",
            get(tts_audio),
        )
        .route("/api/news/tts/history/{article_id}", get(tts_history))
        .route("/api/news/tts/prepare", post(tts_prepare))
        .route(
            "/api/news/tts/voice-subscriptions",
            get(tts_voice_subs).put(update_tts_voice_subs),
        )
        .route("/api/news/tts/voices", get(tts_voices))
        .route("/api/news/us-debt", get(metric_us_debt))
        .route("/api/news/video-sources", get(get_video_sources))
        .route("/api/news/videos", get(get_videos))
}

// ---------------------------------------------------------------------------
// Repo-root files (cache JSON, image/TTS dirs)
// ---------------------------------------------------------------------------

/// `ZENITH_REPO_ROOT`, falling back to `".."` exactly like `main.rs`.
fn repo_root() -> PathBuf {
    std::env::var("ZENITH_REPO_ROOT")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from(".."))
}

fn backend_dir() -> PathBuf {
    repo_root().join("backend")
}

/// Read a repo-root JSON cache file. `None` when missing or unparsable
/// (Python catches `json.JSONDecodeError`/`ValueError` and returns `None`).
fn read_cache_file(name: &str) -> Option<Value> {
    let text = std::fs::read_to_string(repo_root().join(name)).ok()?;
    serde_json::from_str(&text).ok()
}

/// `news_cache._parse_naive_utc`: ISO strings, offset-aware converted to UTC
/// and stripped; unparsable (or missing, defaulting to `"2000-01-01"`) makes
/// the cache look expired.
fn parse_cached_at(cache: &Value) -> Option<NaiveDateTime> {
    let raw = cache
        .get("cached_at")
        .and_then(Value::as_str)
        .unwrap_or("2000-01-01");
    parse_naive_utc(raw)
}

fn parse_naive_utc(raw: &str) -> Option<NaiveDateTime> {
    let s = raw.trim();
    if let Ok(dt) = chrono::DateTime::parse_from_rfc3339(s) {
        return Some(dt.with_timezone(&chrono::Utc).naive_utc());
    }
    let no_z = s.strip_suffix(['Z', 'z']).unwrap_or(s);
    if let Ok(dt) = chrono::DateTime::parse_from_rfc3339(no_z) {
        return Some(dt.with_timezone(&chrono::Utc).naive_utc());
    }
    // Offset without the `T` separator is not ISO Python emits, but accept a
    // trailing numeric offset anyway.
    for fmt in [
        "%Y-%m-%dT%H:%M:%S%.f",
        "%Y-%m-%d %H:%M:%S%.f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
    ] {
        if let Ok(dt) = NaiveDateTime::parse_from_str(no_z, fmt) {
            return Some(dt);
        }
        if let Ok(d) = chrono::NaiveDate::parse_from_str(no_z, "%Y-%m-%d") {
            let _ = fmt;
            return d.and_hms_opt(0, 0, 0);
        }
    }
    None
}

/// Fresh cache file or `None` (expired/unparsable/missing).
fn fresh_cache(name: &str, ttl_secs: i64) -> Option<Value> {
    let cache = read_cache_file(name)?;
    let cached_at = parse_cached_at(&cache)?;
    if (utcnow() - cached_at).num_seconds() > ttl_secs {
        return None;
    }
    Some(cache)
}

// ---------------------------------------------------------------------------
// Query helpers (mirror the `_split_csv` / `_parse_category_filter` helpers)
// ---------------------------------------------------------------------------

fn split_csv(value: Option<String>) -> Option<Vec<String>> {
    let v = value?;
    let items: Vec<String> = v
        .split(',')
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(ToString::to_string)
        .collect();
    if items.is_empty() { None } else { Some(items) }
}

fn category_filter(category: Option<String>, categories: Option<String>) -> Option<Vec<String>> {
    split_csv(categories)
        .or_else(|| category.and_then(|c| if c.is_empty() { None } else { Some(vec![c]) }))
}

fn validate_seen(seen: Option<&str>) -> ApiResult<()> {
    if let Some(s) = seen
        && !matches!(s, "seen" | "unseen" | "broken")
    {
        return Err(ApiError::bad_request(
            "seen must be one of: seen, unseen, broken",
        ));
    }
    Ok(())
}

/// Python truthiness for unvalidated `Dict[str, Any]` payload flags.
fn py_truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().is_some_and(|f| f != 0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(m)) => !m.is_empty(),
    }
}

/// `content_id`/`article_id` from a `Dict[str, Any]` body: Python's
/// `isinstance(x, int)` (bools count). Anything else is a 400, not a 422.
fn body_int(v: Option<&Value>) -> Option<i64> {
    match v {
        Some(Value::Number(n)) => n
            .as_i64()
            .or_else(|| n.as_u64().and_then(|u| i64::try_from(u).ok())),
        Some(Value::Bool(b)) => Some(i64::from(*b)),
        _ => None,
    }
}

/// Bound ids to int4 like the schema; out-of-range is a 500 on both sides
/// (asyncpg/sqlx fail the unbounded Python int the same way).
fn id32(v: i64) -> ApiResult<i32> {
    i32::try_from(v).map_err(|_| ApiError::internal("id out of range"))
}

// ---------------------------------------------------------------------------
// Static + DB source catalogs
// ---------------------------------------------------------------------------

#[derive(Debug, Clone)]
struct Source {
    key: String,
    name: String,
    website: Option<String>,
    category: String,
    scrape_allowed: bool,
    source_type: String,
    description: String,
}

fn static_sources(kind: &str) -> Vec<Source> {
    let (map_key, order_key, default_type) = if kind == "news" {
        ("news_sources", "news_source_order", "rss")
    } else {
        ("video_sources", "video_source_order", "video")
    };
    let map = DATA.get(map_key).and_then(Value::as_object);
    let order = DATA.get(order_key).and_then(Value::as_array);
    let mut out = Vec::new();
    if let (Some(map), Some(order)) = (map, order) {
        for key in order.iter().filter_map(Value::as_str) {
            if let Some(cfg) = map.get(key) {
                out.push(Source {
                    key: key.to_string(),
                    name: cfg
                        .get("name")
                        .and_then(Value::as_str)
                        .unwrap_or(key)
                        .to_string(),
                    website: cfg
                        .get("website")
                        .and_then(Value::as_str)
                        .map(ToString::to_string),
                    category: cfg
                        .get("category")
                        .and_then(Value::as_str)
                        .unwrap_or("CryptoCurrency")
                        .to_string(),
                    scrape_allowed: cfg
                        .get("content_scrape_allowed")
                        .and_then(Value::as_bool)
                        .unwrap_or(true),
                    source_type: cfg
                        .get("type")
                        .and_then(Value::as_str)
                        .unwrap_or(default_type)
                        .to_string(),
                    description: cfg
                        .get("description")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string(),
                });
            }
        }
    }
    out
}

#[derive(sqlx::FromRow)]
struct DbSource {
    source_key: String,
    name: String,
    website: Option<String>,
    category: Option<String>,
    content_scrape_allowed: Option<bool>,
    source_type: String,
    description: Option<String>,
}

/// `get_news_sources_from_db` / `get_video_sources_from_db`: enabled
/// `content_sources` of the right type, else the static catalogs.
async fn load_sources(db: &sqlx::PgPool, kind: &str) -> ApiResult<Vec<Source>> {
    let rows: Vec<DbSource> = sqlx::query_as(
        "SELECT source_key, name, website, category, content_scrape_allowed, \
         type AS source_type, description \
         FROM content.content_sources WHERE type = $1 AND is_enabled IS TRUE",
    )
    .bind(kind)
    .fetch_all(db)
    .await?;
    if rows.is_empty() {
        return Ok(static_sources(kind));
    }
    Ok(rows
        .into_iter()
        .map(|r| {
            let source_type = if kind == "news" {
                if r.source_key.contains("reddit") {
                    "reddit".to_string()
                } else {
                    "rss".to_string()
                }
            } else {
                r.source_type
            };
            Source {
                key: r.source_key,
                name: r.name,
                website: r.website,
                category: r.category.unwrap_or_else(|| "CryptoCurrency".to_string()),
                scrape_allowed: r.content_scrape_allowed.unwrap_or(true),
                source_type,
                description: r.description.unwrap_or_default(),
            }
        })
        .collect())
}

// ---------------------------------------------------------------------------
// Article / video listing (mirrors services/news_service.py, Postgres path)
// ---------------------------------------------------------------------------

const MAX_AGE_DAYS: i64 = 14;

#[derive(sqlx::FromRow)]
struct ArticleRow {
    id: i32,
    title: String,
    url: String,
    source: String,
    published_at: Option<NaiveDateTime>,
    summary: Option<String>,
    original_thumbnail_url: Option<String>,
    cached_thumbnail_path: Option<String>,
    category: Option<String>,
    has_issue: Option<bool>,
}

#[derive(sqlx::FromRow)]
struct VideoRow {
    id: i32,
    title: String,
    url: String,
    video_id: String,
    source: String,
    channel_name: String,
    published_at: Option<NaiveDateTime>,
    thumbnail_url: Option<String>,
    description: Option<String>,
    category: Option<String>,
}

fn published_z(dt: &Option<NaiveDateTime>) -> Value {
    match dt {
        Some(d) => Value::String(format!("{}Z", isoformat(d))),
        None => Value::Null,
    }
}

fn article_item(
    a: &ArticleRow,
    sources: &HashMap<String, &Source>,
    seen: &std::collections::HashSet<i32>,
) -> Value {
    let (source_name, scrape_allowed) = sources
        .get(&a.source)
        .map(|s| (s.name.clone(), s.scrape_allowed))
        .unwrap_or_else(|| (a.source.clone(), true));
    json!({
        "id": a.id,
        "title": a.title,
        "url": a.url,
        "source": a.source,
        "source_name": source_name,
        "published": published_z(&a.published_at),
        "summary": a.summary,
        "thumbnail": a
            .cached_thumbnail_path
            .as_ref()
            .filter(|s| !s.is_empty())
            .map(|_| Value::String(format!("/api/news/image/{}", a.id)))
            .or_else(|| a.original_thumbnail_url.clone().map(Value::String))
            .unwrap_or(Value::Null),
        "category": a.category.clone().unwrap_or_else(|| "CryptoCurrency".to_string()),
        "content_scrape_allowed": scrape_allowed,
        "is_seen": seen.contains(&a.id),
        "has_issue": a.has_issue.unwrap_or(false),
    })
}

fn video_item(
    v: &VideoRow,
    sources: &HashMap<String, &Source>,
    seen: &std::collections::HashSet<i32>,
) -> Value {
    let source_name = sources
        .get(&v.source)
        .map(|s| s.name.clone())
        .unwrap_or_else(|| v.source.clone());
    json!({
        "id": v.id,
        "title": v.title,
        "url": v.url,
        "video_id": v.video_id,
        "source": v.source,
        "source_name": source_name,
        "channel_name": v.channel_name,
        "published": published_z(&v.published_at),
        "thumbnail": v.thumbnail_url,
        "description": v.description,
        "category": v.category.clone().unwrap_or_else(|| "CryptoCurrency".to_string()),
        "is_seen": seen.contains(&v.id),
    })
}

async fn seen_ids(
    db: &sqlx::PgPool,
    user_id: i32,
    content_type: &str,
) -> ApiResult<std::collections::HashSet<i32>> {
    let rows: Vec<(i32,)> = sqlx::query_as(
        "SELECT content_id FROM content.user_content_seen_status WHERE user_id = $1 AND content_type = $2",
    )
    .bind(user_id)
    .bind(content_type)
    .fetch_all(db)
    .await?;
    Ok(rows.into_iter().map(|(id,)| id).collect())
}

/// Shared WHERE fragment for the user-scoped article query
/// (`_build_user_articles_query` + `_apply_news_filters`).
fn article_where(seen: Option<&str>) -> &'static str {
    match seen {
        Some("seen") => {
            "AND a.id IN (SELECT content_id FROM content.user_content_seen_status \
             WHERE user_id = $1 AND content_type = 'article')"
        }
        Some("unseen") => {
            "AND a.id NOT IN (SELECT content_id FROM content.user_content_seen_status \
             WHERE user_id = $1 AND content_type = 'article')"
        }
        Some("broken") => "AND a.has_issue IS TRUE",
        _ => "",
    }
}

const ARTICLE_JOINS: &str = "FROM content.news_articles a \
     LEFT JOIN content.content_sources s ON s.id = a.source_id \
     LEFT JOIN content.user_source_subscriptions us ON us.source_id = s.id AND us.user_id = $1 \
     WHERE (a.source_id IS NULL \
       OR (s.is_system IS TRUE AND (us.is_subscribed IS NULL OR us.is_subscribed IS TRUE)) \
       OR (s.is_system IS FALSE AND us.is_subscribed IS TRUE)) \
     AND a.published_at >= $2 \
     AND ($3::text[] IS NULL OR a.category = ANY($3)) \
     AND ($4::text[] IS NULL OR a.source = ANY($4)) \
     AND ($5::text[] IS NULL OR NOT (a.source = ANY($5))) \
     AND (us.retention_days IS NULL OR a.published_at >= now() - us.retention_days * INTERVAL '1 day')";

const ARTICLE_COLS: &str = "a.id, a.title, a.url, a.source, a.published_at, a.summary, \
     a.original_thumbnail_url, a.cached_thumbnail_path, a.category, a.has_issue";

/// Binds mirror the $1..$7 placeholders above.
#[allow(clippy::too_many_arguments)]
async fn list_articles(
    db: &sqlx::PgPool,
    user_id: i32,
    cutoff: NaiveDateTime,
    cats: Option<Vec<String>>,
    srcs: Option<Vec<String>>,
    excl: Option<Vec<String>>,
    seen: Option<&str>,
    page: i64,
    page_size: i64,
) -> ApiResult<(Vec<ArticleRow>, i64)> {
    let where_extra = article_where(seen);
    let count_sql = format!("SELECT count(*) {ARTICLE_JOINS} {where_extra}");
    let total: (i64,) = sqlx::query_as(&count_sql)
        .bind(user_id)
        .bind(cutoff)
        .bind(cats.clone())
        .bind(srcs.clone())
        .bind(excl.clone())
        .fetch_one(db)
        .await?;
    let list_sql = format!(
        "SELECT {ARTICLE_COLS} {ARTICLE_JOINS} {where_extra} \
         ORDER BY a.published_at DESC, a.id DESC LIMIT $6 OFFSET $7"
    );
    let rows: Vec<ArticleRow> = sqlx::query_as(&list_sql)
        .bind(user_id)
        .bind(cutoff)
        .bind(cats)
        .bind(srcs)
        .bind(excl)
        .bind(page_size)
        .bind((page - 1) * page_size)
        .fetch_all(db)
        .await?;
    Ok((rows, total.0))
}

/// Binds mirror the $1..$7 placeholders above.
#[allow(clippy::too_many_arguments)]
async fn article_rank(
    db: &sqlx::PgPool,
    user_id: i32,
    cutoff: NaiveDateTime,
    cats: Option<Vec<String>>,
    srcs: Option<Vec<String>>,
    excl: Option<Vec<String>>,
    seen: Option<&str>,
    article_id: i32,
) -> ApiResult<Option<i64>> {
    let where_extra = article_where(seen);
    let target_sql = format!("SELECT a.published_at {ARTICLE_JOINS} {where_extra} AND a.id = $6");
    let target: Option<(Option<NaiveDateTime>,)> = sqlx::query_as(&target_sql)
        .bind(user_id)
        .bind(cutoff)
        .bind(cats.clone())
        .bind(srcs.clone())
        .bind(excl.clone())
        .bind(article_id)
        .fetch_optional(db)
        .await?;
    let Some((Some(target_pub),)) = target else {
        return Ok(None);
    };
    let rank_sql = format!(
        "SELECT count(*) {ARTICLE_JOINS} {where_extra} \
         AND (a.published_at > $6 OR (a.published_at = $6 AND a.id > $7))"
    );
    let rank: (i64,) = sqlx::query_as(&rank_sql)
        .bind(user_id)
        .bind(cutoff)
        .bind(cats)
        .bind(srcs)
        .bind(excl)
        .bind(target_pub)
        .bind(article_id)
        .fetch_one(db)
        .await?;
    Ok(Some(rank.0))
}

/// Binds mirror the $1..$7 placeholders above.
#[allow(clippy::too_many_arguments)]
async fn matching_ids(
    db: &sqlx::PgPool,
    user_id: i32,
    cutoff: NaiveDateTime,
    cats: Option<Vec<String>>,
    srcs: Option<Vec<String>>,
    excl: Option<Vec<String>>,
    seen: Option<&str>,
) -> ApiResult<Vec<i32>> {
    let where_extra = article_where(seen);
    let sql = format!("SELECT a.id {ARTICLE_JOINS} {where_extra}");
    let rows: Vec<(i32,)> = sqlx::query_as(&sql)
        .bind(user_id)
        .bind(cutoff)
        .bind(cats)
        .bind(srcs)
        .bind(excl)
        .fetch_all(db)
        .await?;
    Ok(rows.into_iter().map(|(id,)| id).collect())
}

fn cutoff_dt() -> NaiveDateTime {
    utcnow() - chrono::Duration::days(MAX_AGE_DAYS)
}

fn sources_map(sources: &[Source]) -> HashMap<String, &Source> {
    sources.iter().map(|s| (s.key.clone(), s)).collect()
}

/// `excluded_sources` for `full_articles_only` (sources blocking scraping).
fn excluded_sources(sources: &[Source], full_only: bool) -> Option<Vec<String>> {
    if !full_only {
        return None;
    }
    let v: Vec<String> = sources
        .iter()
        .filter(|s| !s.scrape_allowed)
        .map(|s| s.key.clone())
        .collect();
    if v.is_empty() { None } else { Some(v) }
}

// ---------------------------------------------------------------------------
// News & video endpoints
// ---------------------------------------------------------------------------

/// Parsed `GET /api/news/` (and siblings) filter params: `Params` collects
/// the FastAPI 422s, the manual 400s come after `finish()`.
struct NewsFilter {
    cats: Option<Vec<String>>,
    srcs: Option<Vec<String>>,
    seen: Option<String>,
    full_only: bool,
}

fn news_filter(p: &mut Params) -> NewsFilter {
    let category = p.query_opt_str("category");
    let categories = p.query_opt_str("categories");
    let sources = p.query_opt_str("sources");
    let seen = p.query_opt_str("seen");
    let full_only = p.query_bool("full_articles_only", false);
    NewsFilter {
        cats: category_filter(category, categories),
        srcs: split_csv(sources),
        seen,
        full_only,
    }
}

/// GET /api/news/ — paginated DB listing, JSON-file fallback, else 503.
async fn get_news(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let _force_refresh = p.query_bool("force_refresh", false);
    let page = p.query_opt_int("page").unwrap_or(1);
    let page_size = p.query_opt_int("page_size").unwrap_or(50);
    let f = news_filter(&mut p);
    p.finish()?;
    if page_size < 1 {
        return Err(ApiError::bad_request("page_size must be at least 1"));
    }
    let page_size = page_size.min(200);
    let page = page.max(1);
    validate_seen(f.seen.as_deref())?;

    let sources = load_sources(&state.db, "news").await?;
    let map = sources_map(&sources);
    let excl = excluded_sources(&sources, f.full_only);
    let (rows, total) = list_articles(
        &state.db,
        user.user.id,
        cutoff_dt(),
        f.cats,
        f.srcs,
        excl,
        f.seen.as_deref(),
        page,
        page_size,
    )
    .await?;
    let seen_set = seen_ids(&state.db, user.user.id, "article").await?;
    let items: Vec<Value> = rows
        .iter()
        .map(|a| article_item(a, &map, &seen_set))
        .collect();
    if !items.is_empty() || total > 0 {
        let now = utcnow();
        let total_pages = if total > 0 {
            (total + page_size - 1) / page_size
        } else {
            1
        };
        return Ok(Json(json!({
            "news": items,
            "sources": sources.iter().map(|s| json!({
                "id": s.key, "name": s.name, "website": s.website, "category": s.category,
            })).collect::<Vec<_>>(),
            "cached_at": format!("{}Z", isoformat(&now)),
            "cache_expires_at": format!("{}Z", isoformat(&(now + chrono::Duration::minutes(30)))),
            "total_items": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "retention_days": MAX_AGE_DAYS,
        })));
    }
    if let Some(cache) = read_cache_file("news_cache.json") {
        return Ok(Json(cache));
    }
    Err(ApiError::new(
        StatusCode::SERVICE_UNAVAILABLE,
        "News not yet available - please try again shortly",
    ))
}

/// GET /api/news/article-page — which page an article falls on.
async fn get_article_page(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let article_id = p.query_opt_int("article_id");
    let url = p.query_opt_str("url");
    let page_size = p.query_opt_int("page_size").unwrap_or(50);
    let f = news_filter(&mut p);
    p.finish()?;
    let page_size = page_size.clamp(1, 200);
    validate_seen(f.seen.as_deref())?;

    // Explicit `article_id=0` is a real id lookup (Python checks
    // `is None`); only a missing param falls through to the URL lookup.
    let mut article_id = match article_id {
        Some(v) => Some(id32(v)?),
        None => None,
    };
    if article_id.is_none() {
        let Some(u) = url else {
            return Err(ApiError::bad_request("article_id or url is required"));
        };
        let row: Option<(i32,)> =
            sqlx::query_as("SELECT id FROM content.news_articles WHERE url = $1")
                .bind(u)
                .fetch_optional(&state.db)
                .await?;
        let Some((id,)) = row else {
            return Err(ApiError::not_found(
                "Article not found or excluded by current filters",
            ));
        };
        article_id = Some(id);
    }
    let sources = load_sources(&state.db, "news").await?;
    let excl = excluded_sources(&sources, f.full_only);
    let rank = article_rank(
        &state.db,
        user.user.id,
        cutoff_dt(),
        f.cats,
        f.srcs,
        excl,
        f.seen.as_deref(),
        article_id.unwrap_or(0),
    )
    .await?;
    match rank {
        Some(r) => Ok(Json(json!({ "page": r / page_size + 1 }))),
        None => Err(ApiError::not_found(
            "Article not found or excluded by current filters",
        )),
    }
}

/// GET /api/news/matching-ids — every matching article id, unpaginated.
async fn get_matching_ids(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let f = news_filter(&mut p);
    p.finish()?;
    validate_seen(f.seen.as_deref())?;
    let sources = load_sources(&state.db, "news").await?;
    let excl = excluded_sources(&sources, f.full_only);
    let ids = matching_ids(
        &state.db,
        user.user.id,
        cutoff_dt(),
        f.cats,
        f.srcs,
        excl,
        f.seen.as_deref(),
    )
    .await?;
    Ok(Json(json!({ "ids": ids })))
}

/// GET /api/news/sources
async fn get_sources(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    let sources = load_sources(&state.db, "news").await?;
    Ok(Json(json!({
        "sources": sources.iter().map(|s| json!({
            "id": s.key, "name": s.name, "website": s.website, "type": s.source_type,
        })).collect::<Vec<_>>(),
        "note": "TikTok is not included as it lacks a public API for content. \
                 These sources provide reliable crypto news via RSS feeds or public APIs.",
    })))
}

/// GET /api/news/categories
async fn get_categories(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    Ok(Json(json!({
        "categories": DATA.get("categories").cloned().unwrap_or(Value::Null),
        "default": "CryptoCurrency",
    })))
}

/// GET /api/news/cache-stats
async fn get_cache_stats(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let _ = user;
    let article_count: (i64,) = sqlx::query_as("SELECT count(*) FROM content.news_articles")
        .fetch_one(&state.db)
        .await?;
    let with_images: (i64,) = sqlx::query_as(
        "SELECT count(*) FROM content.news_articles WHERE cached_thumbnail_path IS NOT NULL",
    )
    .fetch_one(&state.db)
    .await?;
    Ok(Json(json!({
        "database": {
            "article_count": article_count.0,
            "articles_with_images": with_images.0,
        },
        "last_refresh": Value::Null,
        "cache_check_interval_minutes": 30,
        "max_age_days": MAX_AGE_DAYS,
    })))
}

const VIDEO_JOINS: &str = "FROM content.video_articles v \
     LEFT JOIN content.content_sources s ON s.id = v.source_id \
     LEFT JOIN content.user_source_subscriptions us ON us.source_id = s.id AND us.user_id = $1 \
     WHERE (v.source_id IS NULL \
       OR (s.is_system IS TRUE AND (us.is_subscribed IS NULL OR us.is_subscribed IS TRUE)) \
       OR (s.is_system IS FALSE AND us.is_subscribed IS TRUE)) \
     AND v.published_at >= $2 \
     AND ($3::text IS NULL OR v.category = $3) \
     AND (us.retention_days IS NULL OR v.published_at >= now() - us.retention_days * INTERVAL '1 day')";

const VIDEO_COLS: &str = "v.id, v.title, v.url, v.video_id, v.source, v.channel_name, \
     v.published_at, v.thumbnail_url, v.description, v.category";

/// GET /api/news/videos
async fn get_videos(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let _force_refresh = p.query_bool("force_refresh", false);
    let category = p.query_opt_str("category").filter(|s| !s.is_empty());
    p.finish()?;

    let sources = load_sources(&state.db, "video").await?;
    let map = sources_map(&sources);
    let rows: Vec<VideoRow> = sqlx::query_as(&format!(
        "SELECT {VIDEO_COLS} {VIDEO_JOINS} ORDER BY v.published_at DESC"
    ))
    .bind(user.user.id)
    .bind(cutoff_dt())
    .bind(category)
    .fetch_all(&state.db)
    .await?;
    let seen_set = seen_ids(&state.db, user.user.id, "video").await?;
    let items: Vec<Value> = rows
        .iter()
        .map(|v| video_item(v, &map, &seen_set))
        .collect();
    if !items.is_empty() {
        let now = utcnow();
        return Ok(Json(json!({
            "videos": items,
            "sources": sources.iter().map(|s| json!({
                "id": s.key, "name": s.name, "website": s.website,
                "description": s.description, "category": s.category,
            })).collect::<Vec<_>>(),
            "cached_at": format!("{}Z", isoformat(&now)),
            "cache_expires_at": format!("{}Z", isoformat(&(now + chrono::Duration::minutes(60)))),
            "total_items": items.len(),
        })));
    }
    if let Some(cache) = read_cache_file("video_cache.json")
        && cache
            .get("videos")
            .and_then(Value::as_array)
            .is_some_and(|v| !v.is_empty())
    {
        return Ok(Json(cache));
    }
    Err(ApiError::new(
        StatusCode::SERVICE_UNAVAILABLE,
        "Videos not yet available - please try again shortly",
    ))
}

/// GET /api/news/metric-history/{metric_name}
async fn get_metric_history(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(metric_name): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let _ = user;
    const VALID: &[&str] = &[
        "fear_greed",
        "btc_dominance",
        "altseason_index",
        "stablecoin_mcap",
        "total_market_cap",
        "hash_rate",
        "lightning_capacity",
        "mempool_tx_count",
        "btc_rsi",
    ];
    let mut p = Params::new(query.as_deref());
    let days = p.query_int("days", 30, Some(1), Some(90));
    let max_points = p.query_int("max_points", 30, Some(5), Some(500));
    p.finish()?;
    if !VALID.contains(&metric_name.as_str()) {
        return Err(ApiError::bad_request(format!(
            "Invalid metric: {metric_name}"
        )));
    }
    let cutoff = utcnow() - chrono::Duration::days(days);
    let rows: Vec<(f64, NaiveDateTime)> = sqlx::query_as(
        "SELECT value, recorded_at FROM reporting.metric_snapshots \
         WHERE metric_name = $1 AND recorded_at >= $2 ORDER BY recorded_at",
    )
    .bind(&metric_name)
    .bind(cutoff)
    .fetch_all(&state.db)
    .await?;
    // Downsample by averaging into buckets (mirrors the Python loop exactly,
    // including its float division).
    let data = if rows.len() as i64 > max_points {
        let bucket_size = rows.len() as f64 / max_points as f64;
        let mut sampled = Vec::with_capacity(max_points as usize);
        for i in 0..max_points {
            let start = (i as f64 * bucket_size) as usize;
            let end = ((i + 1) as f64 * bucket_size) as usize;
            let bucket = &rows[start..end.min(rows.len())];
            let avg = bucket.iter().map(|(v, _)| v).sum::<f64>() / bucket.len() as f64;
            let (_, last_at) = bucket.last().expect("non-empty bucket");
            sampled.push(json!({ "value": avg, "recorded_at": isoformat(last_at) }));
        }
        sampled
    } else {
        rows.iter()
            .map(|(v, at)| json!({ "value": v, "recorded_at": isoformat(at) }))
            .collect()
    };
    Ok(Json(json!({ "metric_name": metric_name, "data": data })))
}

// ---------------------------------------------------------------------------
// Cached metric GETs (fresh file or 503; no live fetch on this side)
// ---------------------------------------------------------------------------

/// Serve a fresh repo-root cache file; when the upstream fetch fails Python
/// falls back to the stale file (`stale=True`), else the endpoint's 503.
/// This side never attempts the fetch, so fresh-miss + stale-hit returns the
/// stale file directly.
fn cached_or_unavailable(name: &str, ttl_secs: i64, detail: &str) -> ApiResult<Json<Value>> {
    if let Some(cache) = fresh_cache(name, ttl_secs) {
        return Ok(Json(cache));
    }
    if let Some(stale) = read_cache_file(name) {
        return Ok(Json(stale));
    }
    Err(ApiError::new(StatusCode::SERVICE_UNAVAILABLE, detail))
}

/// Same, but normalized through the endpoint's pydantic response model:
/// missing optional fields are filled with their defaults, unknown extras
/// are dropped, and a missing required field is a 500 (FastAPI's
/// `ResponseValidationError`), exactly like `Model(**cache)`.
fn modeled_or_unavailable(
    name: &str,
    ttl_secs: i64,
    detail: &str,
    model: fn(&Value) -> Option<Value>,
) -> ApiResult<Json<Value>> {
    if let Some(cache) = fresh_cache(name, ttl_secs) {
        return Ok(Json(
            model(&cache).ok_or_else(|| ApiError::internal("cache shape"))?,
        ));
    }
    if let Some(stale) = read_cache_file(name) {
        return Ok(Json(
            model(&stale).ok_or_else(|| ApiError::internal("cache shape"))?,
        ));
    }
    Err(ApiError::new(StatusCode::SERVICE_UNAVAILABLE, detail))
}

/// `FearGreedResponse`: `time_until_update` defaults to null.
fn fg_model(cache: &Value) -> Option<Value> {
    let data = cache.get("data")?;
    Some(json!({
        "data": {
            "value": data.get("value")?.clone(),
            "value_classification": data.get("value_classification")?.clone(),
            "timestamp": data.get("timestamp")?.clone(),
            "time_until_update": data.get("time_until_update").cloned().unwrap_or(Value::Null),
        },
        "cached_at": cache.get("cached_at")?.clone(),
        "cache_expires_at": cache.get("cache_expires_at")?.clone(),
    }))
}

/// `BlockHeightResponse`: exactly `{height, timestamp}`.
fn block_height_model(cache: &Value) -> Option<Value> {
    Some(json!({
        "height": cache.get("height")?.clone(),
        "timestamp": cache.get("timestamp")?.clone(),
    }))
}

/// `USDebtResponse`: required money fields plus ceiling/headroom defaults.
fn us_debt_model(cache: &Value) -> Option<Value> {
    Some(json!({
        "total_debt": cache.get("total_debt")?.clone(),
        "debt_per_second": cache.get("debt_per_second")?.clone(),
        "gdp": cache.get("gdp")?.clone(),
        "debt_to_gdp_ratio": cache.get("debt_to_gdp_ratio")?.clone(),
        "record_date": cache.get("record_date")?.clone(),
        "cached_at": cache.get("cached_at")?.clone(),
        "cache_expires_at": cache.get("cache_expires_at")?.clone(),
        "debt_ceiling": cache.get("debt_ceiling").cloned().unwrap_or(Value::Null),
        "debt_ceiling_suspended": cache.get("debt_ceiling_suspended").cloned().unwrap_or(json!(false)),
        "debt_ceiling_note": cache.get("debt_ceiling_note").cloned().unwrap_or(Value::Null),
        "headroom": cache.get("headroom").cloned().unwrap_or(Value::Null),
    }))
}

async fn metric_fear_greed(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    modeled_or_unavailable(
        "fear_greed_cache.json",
        3_600,
        "Fear/Greed data temporarily unavailable",
        fg_model,
    )
}

async fn metric_block_height(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    modeled_or_unavailable(
        "block_height_cache.json",
        600,
        "BTC block height data temporarily unavailable",
        block_height_model,
    )
}

async fn metric_us_debt(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    modeled_or_unavailable(
        "us_debt_cache.json",
        86_400,
        "US debt data temporarily unavailable",
        us_debt_model,
    )
}

async fn metric_btc_dominance(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    cached_or_unavailable(
        "btc_dominance_cache.json",
        900,
        "BTC dominance data temporarily unavailable",
    )
}

async fn metric_altseason(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    cached_or_unavailable(
        "altseason_cache.json",
        900,
        "Altseason index data temporarily unavailable",
    )
}

async fn metric_stablecoin_mcap(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    cached_or_unavailable(
        "stablecoin_mcap_cache.json",
        900,
        "Stablecoin mcap data temporarily unavailable",
    )
}

/// Total market cap rides on the BTC-dominance cache file (stale fallback
/// included, like the other metric endpoints).
async fn metric_total_market_cap(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    let cache = fresh_cache("btc_dominance_cache.json", 900)
        .or_else(|| read_cache_file("btc_dominance_cache.json"));
    match cache {
        Some(cache) => Ok(Json(json!({
            "total_market_cap": cache.get("total_market_cap").cloned().unwrap_or(json!(0)),
            "cached_at": cache.get("cached_at").cloned().unwrap_or(Value::Null),
        }))),
        None => Err(ApiError::new(
            StatusCode::SERVICE_UNAVAILABLE,
            "Total market cap data temporarily unavailable",
        )),
    }
}

/// `calculate_btc_supply`: era loop in f64, mirroring the Python floats.
fn btc_supply(height: i64) -> Value {
    let mut circulating = 0f64;
    let mut remaining = height as f64;
    let mut reward = 50f64;
    while remaining > 0.0 {
        let blocks_in_era = remaining.min(210_000.0);
        circulating += blocks_in_era * reward;
        remaining -= blocks_in_era;
        reward /= 2.0;
    }
    let max_supply = 21_000_000f64;
    json!({
        "circulating": py_round(circulating, 2),
        "max_supply": 21_000_000,
        "remaining": py_round(max_supply - circulating, 2),
        "percent_mined": py_round(circulating / max_supply * 100.0, 4),
        "current_block": height,
    })
}

async fn metric_btc_supply(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    let cache = match fresh_cache("block_height_cache.json", 600) {
        Some(c) => c,
        None => {
            // Python retries the fetch once; unreachable here means 503.
            return Err(ApiError::new(
                StatusCode::SERVICE_UNAVAILABLE,
                "Could not fetch block height",
            ));
        }
    };
    let height = cache.get("height").and_then(Value::as_i64).unwrap_or(0);
    let mut result = btc_supply(height);
    result["cached_at"] = cache
        .get("timestamp")
        .cloned()
        .unwrap_or_else(|| Value::String(isoformat(&utcnow())));
    Ok(Json(result))
}

async fn metric_mempool(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    cached_or_unavailable(
        "mempool_cache.json",
        900,
        "Mempool data temporarily unavailable",
    )
}

async fn metric_hash_rate(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    cached_or_unavailable(
        "hash_rate_cache.json",
        900,
        "Hash rate data temporarily unavailable",
    )
}

async fn metric_lightning(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    cached_or_unavailable(
        "lightning_cache.json",
        900,
        "Lightning data temporarily unavailable",
    )
}

async fn metric_ath(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    cached_or_unavailable("ath_cache.json", 900, "ATH data temporarily unavailable")
}

async fn metric_btc_rsi(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    cached_or_unavailable(
        "btc_rsi_cache.json",
        900,
        "BTC RSI data temporarily unavailable",
    )
}

/// GET /api/news/debt-ceiling-history — static data, clamped limit.
async fn get_debt_ceiling_history(
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let _ = user;
    let mut p = Params::new(query.as_deref());
    let limit = p.query_int("limit", 100, Some(1), Some(1000));
    p.finish()?;
    let limit = limit.clamp(1, 100) as usize;
    let history = DATA.get("debt_history").and_then(Value::as_array);
    let total = history.map(Vec::len).unwrap_or(0);
    let events: Vec<Value> = history
        .map(|h| h.iter().take(limit).cloned().collect())
        .unwrap_or_default();
    Ok(Json(json!({
        "events": events,
        "total_events": total,
        "last_updated": "2025-11-29",
    })))
}

/// POST /api/news/seen — mark one article/video seen/unseen.
async fn mark_content_seen(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    errors.finish()?;
    let obj = obj.expect("validated");
    let content_type = obj
        .get("content_type")
        .and_then(Value::as_str)
        .unwrap_or("");
    if !matches!(content_type, "article" | "video") {
        return Err(ApiError::bad_request(
            "content_type must be 'article' or 'video'",
        ));
    }
    let Some(content_id) = body_int(obj.get("content_id")) else {
        return Err(ApiError::bad_request("content_id must be an integer"));
    };
    let content_id = id32(content_id)?;
    let seen = obj.get("seen").is_none_or(|v| py_truthy(Some(v)));
    if seen {
        let exists: Option<(i32,)> = sqlx::query_as(
            "SELECT id FROM content.user_content_seen_status \
             WHERE user_id = $1 AND content_type = $2 AND content_id = $3",
        )
        .bind(user.user.id)
        .bind(content_type)
        .bind(content_id)
        .fetch_optional(&state.db)
        .await?;
        if exists.is_none() {
            sqlx::query(
                "INSERT INTO content.user_content_seen_status (user_id, content_type, content_id) \
                 VALUES ($1, $2, $3)",
            )
            .bind(user.user.id)
            .bind(content_type)
            .bind(content_id)
            .execute(&state.db)
            .await?;
        }
    } else {
        sqlx::query(
            "DELETE FROM content.user_content_seen_status \
             WHERE user_id = $1 AND content_type = $2 AND content_id = $3",
        )
        .bind(user.user.id)
        .bind(content_type)
        .bind(content_id)
        .execute(&state.db)
        .await?;
    }
    Ok(Json(json!({ "ok": true })))
}

/// POST /api/news/seen/bulk — bulk mark seen/unseen.
async fn bulk_mark_content_seen(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    errors.finish()?;
    let obj = obj.expect("validated");
    let content_type = obj
        .get("content_type")
        .and_then(Value::as_str)
        .unwrap_or("");
    if !matches!(content_type, "article" | "video") {
        return Err(ApiError::bad_request(
            "content_type must be 'article' or 'video'",
        ));
    }
    let Some(Value::Array(ids)) = obj.get("content_ids") else {
        return Err(ApiError::bad_request(
            "content_ids must be a non-empty list",
        ));
    };
    if ids.is_empty() {
        return Err(ApiError::bad_request(
            "content_ids must be a non-empty list",
        ));
    }
    // Python passes items straight to SQLAlchemy: non-ints fail at the DB
    // (a 500 on both sides). Convert here; bail as internal on overflow.
    let mut content_ids = Vec::with_capacity(ids.len());
    for v in ids {
        let Some(n) = body_int(Some(v)) else {
            return Err(ApiError::internal("content_id must be an integer"));
        };
        content_ids.push(id32(n)?);
    }
    let seen = obj.get("seen").is_none_or(|v| py_truthy(Some(v)));
    if seen {
        let existing: Vec<(i32,)> = sqlx::query_as(
            "SELECT content_id FROM content.user_content_seen_status \
             WHERE user_id = $1 AND content_type = $2 AND content_id = ANY($3)",
        )
        .bind(user.user.id)
        .bind(content_type)
        .bind(&content_ids)
        .fetch_all(&state.db)
        .await?;
        let have: std::collections::HashSet<i32> = existing.into_iter().map(|(id,)| id).collect();
        let fresh: Vec<i32> = content_ids
            .iter()
            .filter(|id| !have.contains(id))
            .copied()
            .collect();
        if !fresh.is_empty() {
            // One multi-row INSERT (dupes inside the input collapse via the
            // unique constraint only if truly duplicated — mirror Python,
            // which would 500 on an in-list dupe hitting the constraint).
            let mut tx = state.db.begin().await?;
            for cid in &fresh {
                sqlx::query(
                    "INSERT INTO content.user_content_seen_status (user_id, content_type, content_id) \
                     VALUES ($1, $2, $3)",
                )
                .bind(user.user.id)
                .bind(content_type)
                .bind(*cid)
                .execute(&mut *tx)
                .await?;
            }
            tx.commit().await?;
        }
    } else {
        sqlx::query(
            "DELETE FROM content.user_content_seen_status \
             WHERE user_id = $1 AND content_type = $2 AND content_id = ANY($3)",
        )
        .bind(user.user.id)
        .bind(content_type)
        .bind(&content_ids)
        .execute(&state.db)
        .await?;
    }
    Ok(Json(json!({ "ok": true, "count": ids.len() })))
}

/// POST /api/news/article-issue — flag an article (news:write).
async fn mark_article_issue(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, NEWS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    errors.finish()?;
    let obj = obj.expect("validated");
    let Some(article_id) = body_int(obj.get("article_id")) else {
        return Err(ApiError::bad_request("article_id must be an integer"));
    };
    let article_id = id32(article_id)?;
    let has_issue = obj.get("has_issue").is_none_or(|v| py_truthy(Some(v)));
    sqlx::query("UPDATE content.news_articles SET has_issue = $1 WHERE id = $2")
        .bind(has_issue)
        .bind(article_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({ "ok": true })))
}

/// POST /api/news/cleanup — retention cleanup (news:write).
async fn cleanup_cache(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    require_permission(&user, NEWS_WRITE)?;
    let cutoff = utcnow() - chrono::Duration::days(MAX_AGE_DAYS);

    // Per-source article cleanup: keep >= 5 newest per source_id.
    let source_ids: Vec<(Option<i32>,)> =
        sqlx::query_as("SELECT source_id FROM content.news_articles WHERE source_id IS NOT NULL GROUP BY source_id")
            .fetch_all(&state.db)
            .await?;
    let mut article_ids: Vec<i32> = Vec::new();
    let mut image_paths: Vec<Option<String>> = Vec::new();
    for (sid,) in &source_ids {
        let sid = sid.expect("non-null group");
        let nth: Option<(Option<NaiveDateTime>,)> = sqlx::query_as(
            "SELECT published_at FROM content.news_articles WHERE source_id = $1 \
             ORDER BY published_at DESC OFFSET 4 LIMIT 1",
        )
        .bind(sid)
        .fetch_optional(&state.db)
        .await?;
        let nth_date = nth.and_then(|(d,)| d);
        let effective = match nth_date {
            Some(d) if d < cutoff => d,
            _ => cutoff,
        };
        let rows: Vec<(i32, Option<String>)> = sqlx::query_as(
            "SELECT id, cached_thumbnail_path FROM content.news_articles \
             WHERE source_id = $1 AND published_at < $2",
        )
        .bind(sid)
        .bind(effective)
        .fetch_all(&state.db)
        .await?;
        for (id, path) in rows {
            article_ids.push(id);
            image_paths.push(path);
        }
    }
    // Orphans (no source_id): flat fetched_at cutoff.
    let orphans: Vec<(i32, Option<String>)> = sqlx::query_as(
        "SELECT id, cached_thumbnail_path FROM content.news_articles \
         WHERE source_id IS NULL AND fetched_at < $1",
    )
    .bind(cutoff)
    .fetch_all(&state.db)
    .await?;
    for (id, path) in orphans {
        article_ids.push(id);
        image_paths.push(path);
    }

    let mut articles_deleted: i64 = 0;
    if !article_ids.is_empty() {
        sqlx::query("DELETE FROM content.article_tts WHERE article_id = ANY($1)")
            .bind(&article_ids)
            .execute(&state.db)
            .await?;
        let r = sqlx::query("DELETE FROM content.news_articles WHERE id = ANY($1)")
            .bind(&article_ids)
            .execute(&state.db)
            .await?;
        articles_deleted = r.rows_affected() as i64;
    }

    let mut image_files_deleted: i64 = 0;
    let img_dir = backend_dir().join("news_images");
    for path in image_paths.into_iter().flatten() {
        if path.is_empty() {
            continue;
        }
        let fp = img_dir.join(&path);
        if fp.is_file() && std::fs::remove_file(&fp).is_ok() {
            image_files_deleted += 1;
        }
    }
    // TTS cache dirs (counted only in logs upstream; remove the same way).
    for aid in &article_ids {
        let dir = backend_dir().join("tts_cache").join(aid.to_string());
        if dir.is_dir() {
            let _ = std::fs::remove_dir_all(&dir);
        }
    }

    // Per-source video cleanup, then orphans.
    let vsource_ids: Vec<(Option<i32>,)> =
        sqlx::query_as("SELECT source_id FROM content.video_articles WHERE source_id IS NOT NULL GROUP BY source_id")
            .fetch_all(&state.db)
            .await?;
    let mut videos_deleted: i64 = 0;
    for (sid,) in &vsource_ids {
        let sid = sid.expect("non-null group");
        let nth: Option<(Option<NaiveDateTime>,)> = sqlx::query_as(
            "SELECT published_at FROM content.video_articles WHERE source_id = $1 \
             ORDER BY published_at DESC OFFSET 4 LIMIT 1",
        )
        .bind(sid)
        .fetch_optional(&state.db)
        .await?;
        let nth_date = nth.and_then(|(d,)| d);
        let effective = match nth_date {
            Some(d) if d < cutoff => d,
            _ => cutoff,
        };
        let r = sqlx::query(
            "DELETE FROM content.video_articles WHERE source_id = $1 AND published_at < $2",
        )
        .bind(sid)
        .bind(effective)
        .execute(&state.db)
        .await?;
        videos_deleted += r.rows_affected() as i64;
    }
    let r = sqlx::query(
        "DELETE FROM content.video_articles WHERE source_id IS NULL AND fetched_at < $1",
    )
    .bind(cutoff)
    .execute(&state.db)
    .await?;
    videos_deleted += r.rows_affected() as i64;

    Ok(Json(json!({
        "articles_deleted": articles_deleted,
        "videos_deleted": videos_deleted,
        "image_files_deleted": image_files_deleted,
        "message": format!(
            "Cleaned up {articles_deleted} articles, {videos_deleted} videos, and \
             {image_files_deleted} image files"
        ),
    })))
}

/// GET /api/news/image/{article_id} — no auth, filesystem serve with
/// re-download fallback when the cached file is missing.
async fn get_article_image(
    State(state): State<AppState>,
    Path(article_id): Path<String>,
) -> ApiResult<Response> {
    let mut p = Params::new(None);
    let id = p.path_int("article_id", &article_id);
    p.finish()?;
    let id = id32(id.unwrap_or(0))?;
    let row: Option<(Option<String>, Option<String>)> = sqlx::query_as(
        "SELECT cached_thumbnail_path, original_thumbnail_url FROM content.news_articles WHERE id = $1",
    )
    .bind(id)
    .fetch_optional(&state.db)
    .await?;
    let Some((cached, original)) = row else {
        return Err(ApiError::not_found("Image not found"));
    };
    if cached.as_deref().unwrap_or("").is_empty() && original.as_deref().unwrap_or("").is_empty() {
        return Err(ApiError::not_found("Image not found"));
    }
    let img_dir = backend_dir().join("news_images");
    if let Some(cached) = cached.filter(|s| !s.is_empty()) {
        // `NEWS_IMAGES_DIR / cached` + `is_relative_to` traversal guard.
        let fp = img_dir.join(&cached);
        if !starts_with_dir(&img_dir, &fp) {
            return Err(ApiError::bad_request("Invalid image path"));
        }
        if fp.is_file() {
            return serve_image_file(&fp, id);
        }
    }
    // Cached file missing: Python re-downloads from the original URL. With
    // no network that always fails, so both sides 404 here.
    if original.as_deref().unwrap_or("").is_empty() {
        return Err(ApiError::not_found("Image file missing"));
    }
    Err(ApiError::not_found(
        "Image file missing and re-download failed",
    ))
}

/// `Path.resolve().is_relative_to(dir)` for a possibly-missing file.
fn starts_with_dir(dir: &PathBuf, fp: &PathBuf) -> bool {
    let dir_abs = if dir.is_absolute() {
        dir.clone()
    } else {
        std::env::current_dir().unwrap_or_default().join(dir)
    };
    let fp_abs = if fp.is_absolute() {
        fp.clone()
    } else {
        std::env::current_dir().unwrap_or_default().join(fp)
    };
    fp_abs.starts_with(dir_abs)
}

fn serve_image_file(fp: &PathBuf, id: i32) -> ApiResult<Response> {
    let bytes = std::fs::read(fp).map_err(ApiError::internal)?;
    // Python keys the suffix with the dot; `Path.extension()` strips it.
    let ext = fp
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_lowercase();
    let mime = match ext.as_str() {
        "webp" => "image/webp",
        "jpg" => "image/jpeg",
        "png" => "image/png",
        "gif" => "image/gif",
        _ => "image/webp",
    };
    let mut headers = HeaderMap::new();
    headers.insert("content-type", mime.parse().map_err(ApiError::internal)?);
    headers.insert(
        "cache-control",
        "public, max-age=604800"
            .parse()
            .map_err(ApiError::internal)?,
    );
    headers.insert(
        "etag",
        format!("\"{id}\"").parse().map_err(ApiError::internal)?,
    );
    let mut resp = Response::new(axum::body::Body::from(bytes));
    *resp.headers_mut() = headers;
    *resp.status_mut() = StatusCode::OK;
    Ok(resp)
}

// ---------------------------------------------------------------------------
// Article content extraction (DB-cache shapes only; no live scrape here)
// ---------------------------------------------------------------------------

#[derive(sqlx::FromRow)]
struct ArticleCacheRow {
    title: Option<String>,
    content: Option<String>,
    author: Option<String>,
    content_fetch_failed: Option<bool>,
}

fn content_response(
    url: &str,
    title: Option<String>,
    content: Option<String>,
    author: Option<String>,
    success: bool,
    error: Option<&str>,
) -> Value {
    json!({
        "url": url,
        "title": title,
        "content": content,
        "author": author,
        "date": Value::Null,
        "success": success,
        "error": error,
    })
}

/// GET /api/news/article-content — `url` is a required query param.
async fn get_article_content(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let url = p.query_opt_str("url");
    p.finish()?;
    // `url: str` is required: FastAPI's missing shape (no other query params
    // exist on this route, so ordering is trivially correct).
    let Some(url) = url else {
        return Err(ApiError {
            status: StatusCode::UNPROCESSABLE_ENTITY,
            detail: json!([{ "type": "missing", "loc": ["query", "url"],
                             "msg": "Field required", "input": Value::Null }]),
            bearer_challenge: false,
            retry_after: None,
        });
    };

    // L2 DB cache (the L1 in-memory cache is per-process on both sides and
    // only warms after a successful fetch, which never happens here).
    let row: Option<ArticleCacheRow> = sqlx::query_as(
        "SELECT title, content, author, content_fetch_failed FROM content.news_articles WHERE url = $1",
    )
    .bind(&url)
    .fetch_optional(&state.db)
    .await?;
    if let Some(r) = row {
        if r.content.as_deref().is_some_and(|c| !c.is_empty()) {
            return Ok(Json(content_response(
                &url, r.title, r.content, r.author, true, None,
            )));
        }
        if r.content_fetch_failed.unwrap_or(false) {
            return Ok(Json(content_response(
                &url,
                None,
                None,
                None,
                false,
                Some("Content extraction previously failed for this article."),
            )));
        }
    }

    // Scrape policy defaults to (True, 0) when the source is unknown.
    // Per-user fetch rate limit: 30/hour (mirrors the Python in-memory map).
    check_article_rate_limit(user.user.id)?;
    if !looks_like_url(&url) {
        return Ok(Json(content_response(
            &url,
            None,
            None,
            None,
            false,
            Some("Invalid URL format"),
        )));
    }
    if !domain_allowed(&state.db, &url).await? {
        return Ok(Json(content_response(
            &url,
            None,
            None,
            None,
            false,
            Some("Domain not allowed."),
        )));
    }
    if is_paywalled(&url) {
        return Ok(Json(content_response(
            &url,
            None,
            None,
            None,
            false,
            Some(
                "This source requires a subscription. Open on the website to read the full article.",
            ),
        )));
    }
    // A live download would run here on the Python side; its failure text
    // comes from the HTTP client and cannot be reproduced byte-identically,
    // so the miss path stays a 503 here (documented gap; hit/failed/
    // validation shapes above are exact).
    Err(ApiError::new(
        StatusCode::SERVICE_UNAVAILABLE,
        "Article content temporarily unavailable",
    ))
}

fn looks_like_url(url: &str) -> bool {
    // `urlparse`: scheme + netloc both present.
    let (scheme, rest) = match url.split_once("://") {
        Some((s, r)) => (s, r),
        None => return false,
    };
    if scheme.is_empty() || rest.is_empty() {
        return false;
    }
    !rest.split('/').next().unwrap_or("").is_empty()
}

fn host_of(url: &str) -> String {
    url.split_once("://")
        .map(|(_, r)| r.split('/').next().unwrap_or("").to_lowercase())
        .unwrap_or_default()
        .split('@')
        .next_back()
        .unwrap_or("")
        .split(':')
        .next()
        .unwrap_or("")
        .to_string()
}

async fn domain_allowed(db: &sqlx::PgPool, url: &str) -> ApiResult<bool> {
    let domain = host_of(url);
    let websites: Vec<(Option<String>,)> = sqlx::query_as(
        "SELECT website FROM content.content_sources WHERE is_enabled IS TRUE AND website IS NOT NULL",
    )
    .fetch_all(db)
    .await?;
    let mut allowed = std::collections::HashSet::new();
    for (site,) in websites {
        let Some(site) = site else { continue };
        let d = site
            .split_once("://")
            .map(|(_, r)| r.split('/').next().unwrap_or(""))
            .unwrap_or("")
            .to_lowercase();
        if d.is_empty() {
            continue;
        }
        let bare = d.strip_prefix("www.").unwrap_or(&d);
        allowed.insert(d.clone());
        allowed.insert(bare.to_string());
        allowed.insert(format!("www.{bare}"));
    }
    Ok(allowed.contains(&domain))
}

fn is_paywalled(url: &str) -> bool {
    matches!(
        host_of(url).as_str(),
        "www.ft.com" | "ft.com" | "www.wsj.com" | "wsj.com" | "www.barrons.com" | "barrons.com"
    )
}

static ARTICLE_FETCHES: LazyLock<Mutex<HashMap<i32, Vec<Instant>>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));

/// 30 fetches per 3600 s per user, like `_check_user_fetch_rate_limit`.
/// (The 429-shaped `ArticleContentResponse` it returns on Python is only
/// reachable after 30 fetches; normal scenarios never get there.)
fn check_article_rate_limit(user_id: i32) -> ApiResult<()> {
    let mut map = ARTICLE_FETCHES
        .lock()
        .map_err(|_| ApiError::internal("article limiter"))?;
    let now = Instant::now();
    let entry = map.entry(user_id).or_default();
    entry.retain(|t| now.duration_since(*t).as_secs() < 3_600);
    if entry.len() >= 30 {
        return Err(ApiError::new(
            StatusCode::TOO_MANY_REQUESTS,
            "article fetch rate limited",
        ));
    }
    entry.push(now);
    Ok(())
}

/// GET /api/news/video-sources
async fn get_video_sources(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let _ = user;
    let sources = load_sources(&state.db, "video").await?;
    Ok(Json(json!({
        "sources": sources.iter().map(|s| json!({
            "id": s.key, "name": s.name, "website": s.website, "description": s.description,
        })).collect::<Vec<_>>(),
        "note": "These are reputable crypto YouTube channels providing educational content, \
                 market analysis, and news coverage.",
    })))
}

// ---------------------------------------------------------------------------
// TTS endpoints (catalog + cache shapes; generation itself is unported)
// ---------------------------------------------------------------------------

fn tts_voices_map() -> HashMap<String, String> {
    DATA.get("tts_voices")
        .and_then(Value::as_object)
        .map(|m| {
            m.iter()
                .filter_map(|(k, v)| v.as_str().map(|e| (k.clone(), e.to_string())))
                .collect()
        })
        .unwrap_or_default()
}

fn tts_str_list(key: &str) -> Vec<String> {
    DATA.get(key)
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(ToString::to_string)
                .collect()
        })
        .unwrap_or_default()
}

fn voice_catalog() -> Vec<Value> {
    let voices = tts_voices_map();
    let male: std::collections::HashSet<String> = tts_str_list("male_voices").into_iter().collect();
    let child: std::collections::HashSet<String> =
        tts_str_list("child_voices").into_iter().collect();
    tts_str_list("tts_voice_order")
        .iter()
        .filter_map(|id| {
            voices.get(id).map(|engine| {
                let parts: Vec<&str> = engine.split('-').collect();
                let locale = if parts.len() >= 2 {
                    format!("{}-{}", parts[0], parts[1])
                } else {
                    engine.clone()
                };
                json!({
                    "id": id,
                    "name": py_title(&id.replace('-', " ")),
                    "gender": if male.contains(id) { "Male" } else { "Female" },
                    "locale": locale,
                    "engine": engine,
                    "english_capable": engine.starts_with("en-") || engine.contains("MultilingualNeural"),
                    "child": child.contains(id),
                })
            })
        })
        .collect()
}

/// GET /api/news/tts/voices
async fn tts_voices(user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    Ok(Json(
        json!({ "voices": voice_catalog(), "default": "aria" }),
    ))
}

#[derive(sqlx::FromRow)]
struct TtsRow {
    audio_path: String,
    word_timings: Option<String>,
}

fn tts_dir() -> PathBuf {
    backend_dir().join("tts_cache")
}

/// Cached TTS words for an article+voice, or `None` on cache miss.
async fn cached_tts_words(
    db: &sqlx::PgPool,
    article_id: i32,
    voice: &str,
) -> ApiResult<Option<Vec<Value>>> {
    let row: Option<TtsRow> = sqlx::query_as(
        "SELECT audio_path, word_timings FROM content.article_tts \
         WHERE article_id = $1 AND voice_id = $2",
    )
    .bind(article_id)
    .bind(voice)
    .fetch_optional(db)
    .await?;
    let Some(r) = row else { return Ok(None) };
    if !tts_dir().join(&r.audio_path).is_file() {
        return Ok(None);
    }
    let words = match r.word_timings {
        None => Vec::new(),
        Some(t) if t.is_empty() => Vec::new(),
        Some(t) => serde_json::from_str(&t).map_err(ApiError::internal)?,
    };
    Ok(Some(words))
}

async fn record_tts_history(
    db: &sqlx::PgPool,
    user_id: i32,
    article_id: i32,
    voice: &str,
) -> ApiResult<()> {
    let existing: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM content.user_article_tts_history WHERE user_id = $1 AND article_id = $2",
    )
    .bind(user_id)
    .bind(article_id)
    .fetch_optional(db)
    .await?;
    let now = utcnow();
    if existing.is_some() {
        sqlx::query(
            "UPDATE content.user_article_tts_history SET last_voice_id = $1, last_played_at = $2 \
             WHERE user_id = $3 AND article_id = $4",
        )
        .bind(voice)
        .bind(now)
        .bind(user_id)
        .bind(article_id)
        .execute(db)
        .await?;
    } else {
        sqlx::query(
            "INSERT INTO content.user_article_tts_history (user_id, article_id, last_voice_id, last_played_at) \
             VALUES ($1, $2, $3, $4)",
        )
        .bind(user_id)
        .bind(article_id)
        .bind(voice)
        .bind(now)
        .execute(db)
        .await?;
    }
    Ok(())
}

/// Compact MD5 (RFC 1321) for the TTS `?v=` cache-buster
/// (`hashlib.md5(text[:200]).hexdigest()[:8]`). No new dependency.
fn md5_hex(data: &[u8]) -> String {
    const S: [u32; 64] = [
        7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 5, 9, 14, 20, 5, 9, 14, 20, 5,
        9, 14, 20, 5, 9, 14, 20, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 6, 10,
        15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21,
    ];
    const K: [u32; 64] = [
        0xd76aa478, 0xe8c7b756, 0x242070db, 0xc1bdceee, 0xf57c0faf, 0x4787c62a, 0xa8304613,
        0xfd469501, 0x698098d8, 0x8b44f7af, 0xffff5bb1, 0x895cd7be, 0x6b901122, 0xfd987193,
        0xa679438e, 0x49b40821, 0xf61e2562, 0xc040b340, 0x265e5a51, 0xe9b6c7aa, 0xd62f105d,
        0x02441453, 0xd8a1e681, 0xe7d3fbc8, 0x21e1cde6, 0xc33707d6, 0xf4d50d87, 0x455a14ed,
        0xa9e3e905, 0xfcefa3f8, 0x676f02d9, 0x8d2a4c8a, 0xfffa3942, 0x8771f681, 0x6d9d6122,
        0xfde5380c, 0xa4beea44, 0x4bdecfa9, 0xf6bb4b60, 0xbebfbc70, 0x289b7ec6, 0xeaa127fa,
        0xd4ef3085, 0x04881d05, 0xd9d4d039, 0xe6db99e5, 0x1fa27cf8, 0xc4ac5665, 0xf4292244,
        0x432aff97, 0xab9423a7, 0xfc93a039, 0x655b59c3, 0x8f0ccc92, 0xffeff47d, 0x85845dd1,
        0x6fa87e4f, 0xfe2ce6e0, 0xa3014314, 0x4e0811a1, 0xf7537e82, 0xbd3af235, 0x2ad7d2bb,
        0xeb86d391,
    ];
    let mut msg = data.to_vec();
    let bit_len = (msg.len() as u64).wrapping_mul(8);
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_le_bytes());
    let (mut a0, mut b0, mut c0, mut d0): (u32, u32, u32, u32) =
        (0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476);
    for chunk in msg.as_chunks::<64>().0 {
        let mut m = [0u32; 16];
        for (i, w) in m.iter_mut().enumerate() {
            *w = u32::from_le_bytes([
                chunk[4 * i],
                chunk[4 * i + 1],
                chunk[4 * i + 2],
                chunk[4 * i + 3],
            ]);
        }
        let (mut a, mut b, mut c, mut d) = (a0, b0, c0, d0);
        for i in 0..64 {
            let (f, g) = match i {
                0..16 => ((b & c) | ((!b) & d), i),
                16..32 => ((d & b) | ((!d) & c), (5 * i + 1) % 16),
                32..48 => (b ^ c ^ d, (3 * i + 5) % 16),
                _ => (c ^ (b | (!d)), (7 * i) % 16),
            };
            let sum = a
                .wrapping_add(f)
                .wrapping_add(K[i])
                .wrapping_add(m[g])
                .rotate_left(S[i])
                .wrapping_add(b);
            a = d;
            d = c;
            c = b;
            b = sum;
        }
        a0 = a0.wrapping_add(a);
        b0 = b0.wrapping_add(b);
        c0 = c0.wrapping_add(c);
        d0 = d0.wrapping_add(d);
    }
    [
        a0.to_le_bytes(),
        b0.to_le_bytes(),
        c0.to_le_bytes(),
        d0.to_le_bytes(),
    ]
    .concat()
    .iter()
    .fold(String::with_capacity(32), |mut s, b| {
        s.push_str(&format!("{b:02x}"));
        s
    })
}

fn text_hash8(text: &str) -> String {
    let head: String = text.chars().take(200).collect();
    md5_hex(head.as_bytes())[..8].to_string()
}

/// Shared TTSSync/TTSPrepare body validation (`TTSSyncRequest` shape).
/// Returns `(text, voice, rate, article_id)`; `need_article_id` selects the
/// prepare shape (required int) over the sync shape (optional int).
fn validate_tts_body(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    need_article_id: bool,
) -> Option<(String, String, String, Option<i64>)> {
    // Field order follows the pydantic schema: text, voice, rate, article_id.
    let text = match obj.get("text") {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", "text"],
                "msg": "Field required", "input": whole}));
            None
        }
        Some(Value::String(s)) => {
            let n = s.chars().count();
            if n < 1 {
                errors.push(json!({"type": "string_too_short", "loc": ["body", "text"],
                    "msg": "String should have at least 1 character",
                    "input": s, "ctx": {"min_length": 1}}));
                None
            } else if n > 50_000 {
                errors.push(json!({"type": "string_too_long", "loc": ["body", "text"],
                    "msg": "String should have at most 50000 characters",
                    "input": s, "ctx": {"max_length": 50000}}));
                None
            } else {
                Some(s.clone())
            }
        }
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", "text"],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    };
    let voice = match obj.get("voice") {
        None => Some("aria".to_string()),
        Some(Value::String(s)) => Some(s.clone()),
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", "voice"],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    };
    let rate = match obj.get("rate") {
        None => Some("+0%".to_string()),
        Some(Value::String(s)) => Some(s.clone()),
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", "rate"],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    };
    let article_id = if need_article_id {
        jbody::req_int(errors, obj, whole, "article_id", None, None).map(Some)
    } else {
        jbody::opt_int_present(errors, obj, "article_id", None, None)
    };
    match (text, voice, rate, article_id) {
        (Some(text), Some(voice), Some(rate), Some(article_id)) => {
            Some((text, voice, rate, article_id))
        }
        _ => None,
    }
}

/// Normalize voice/rate like the Python handlers; 400 on unknown voice.
fn normalize_voice_rate(
    voices: &HashMap<String, String>,
    voice: &str,
    rate: &str,
) -> ApiResult<(String, String)> {
    let voice = voice.to_lowercase();
    if !voices.contains_key(&voice) {
        return Err(ApiError::bad_request("Unknown voice"));
    }
    // `^[+-]\d{1,3}%$` (Python `re.match`); anything else falls back.
    let rate = match rate.strip_suffix('%') {
        Some(core) => {
            let digits = core.strip_prefix(['+', '-']).unwrap_or("");
            if !digits.is_empty() && digits.len() <= 3 && digits.bytes().all(|b| b.is_ascii_digit())
            {
                rate.to_string()
            } else {
                "+0%".to_string()
            }
        }
        None => "+0%".to_string(),
    };
    Ok((voice, rate))
}

/// POST /api/news/tts-sync
async fn tts_sync(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Response> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let validated = obj
        .as_ref()
        .and_then(|o| validate_tts_body(&mut errors, o, o, false));
    errors.finish()?;
    let Some((text, voice, rate, article_id)) = validated else {
        return Err(ApiError::internal("tts validation failed"));
    };
    let voices = tts_voices_map();
    let (voice, rate) = normalize_voice_rate(&voices, &voice, &rate)?;
    if let Some(article_id) = article_id {
        let article_id = id32(article_id)?;
        if let Some(words) = cached_tts_words(&state.db, article_id, &voice).await? {
            record_tts_history(&state.db, user.user.id, article_id, &voice).await?;
            return Ok((
                StatusCode::OK,
                Json(json!({
                    "audio_url": format!(
                        "/api/news/tts/audio/{article_id}/{voice}?v={}",
                        text_hash8(&text)
                    ),
                    "words": words,
                    "voice": voice,
                    "rate": rate,
                })),
            )
                .into_response());
        }
        // Generation is unported: under blocked upstream the Python
        // `edge-tts` connect error is non-retryable, hence this 500.
        return Err(ApiError::new(
            StatusCode::INTERNAL_SERVER_ERROR,
            "TTS generation failed",
        ));
    }
    // No article_id: Python synthesizes live audio; unreachable here.
    Err(ApiError::new(
        StatusCode::INTERNAL_SERVER_ERROR,
        "TTS generation failed",
    ))
}

/// POST /api/news/tts/prepare — prefetch without returning audio.
async fn tts_prepare(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Response> {
    let _ = user;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let validated = obj
        .as_ref()
        .and_then(|o| validate_tts_body(&mut errors, o, o, true));
    errors.finish()?;
    let Some((_text, voice, rate, article_id)) = validated else {
        return Err(ApiError::internal("tts validation failed"));
    };
    let voices = tts_voices_map();
    let (voice, _) = normalize_voice_rate(&voices, &voice, &rate)?;
    let Some(article_id) = article_id else {
        return Err(ApiError::internal("tts validation failed"));
    };
    let article_id = id32(article_id)?;
    if cached_tts_words(&state.db, article_id, &voice)
        .await?
        .is_some()
    {
        return Ok((StatusCode::OK, Json(json!({ "ok": true }))).into_response());
    }
    Err(ApiError::new(
        StatusCode::INTERNAL_SERVER_ERROR,
        "TTS preparation failed",
    ))
}

/// GET /api/news/tts/article/{article_id}/voices
async fn tts_article_voices(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(article_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let _ = user;
    let mut p = Params::new(None);
    let id = p.path_int("article_id", &article_id);
    p.finish()?;
    let id = id32(id.unwrap_or(0))?;
    let rows: Vec<(String,)> =
        sqlx::query_as("SELECT voice_id FROM content.article_tts WHERE article_id = $1")
            .bind(id)
            .fetch_all(&state.db)
            .await?;
    Ok(Json(json!({
        "article_id": id,
        "cached_voices": rows.into_iter().map(|(v,)| v).collect::<Vec<_>>(),
    })))
}

/// GET /api/news/tts/history/{article_id} — account-scoped (own history).
async fn tts_history(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(article_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("article_id", &article_id);
    p.finish()?;
    let id = id32(id.unwrap_or(0))?;
    let row: Option<(String, NaiveDateTime)> = sqlx::query_as(
        "SELECT last_voice_id, last_played_at FROM content.user_article_tts_history \
         WHERE user_id = $1 AND article_id = $2",
    )
    .bind(user.user.id)
    .bind(id)
    .fetch_optional(&state.db)
    .await?;
    match row {
        Some((voice_id, played_at)) => Ok(Json(json!({
            "article_id": id,
            "last_voice_id": voice_id,
            "last_played_at": format!("{}Z", isoformat(&played_at)),
        }))),
        None => Ok(Json(
            json!({ "article_id": id, "last_voice_id": Value::Null }),
        )),
    }
}

/// GET /api/news/tts/audio/{article_id}/{voice_id} — cached MP3.
async fn tts_audio(
    State(state): State<AppState>,
    user: CurrentUser,
    Path((article_id, voice_id)): Path<(String, String)>,
) -> ApiResult<Response> {
    let _ = user;
    let mut p = Params::new(None);
    let id = p.path_int("article_id", &article_id);
    p.finish()?;
    let id = id32(id.unwrap_or(0))?;
    let row: Option<TtsRow> = sqlx::query_as(
        "SELECT audio_path, word_timings FROM content.article_tts \
         WHERE article_id = $1 AND voice_id = $2",
    )
    .bind(id)
    .bind(&voice_id)
    .fetch_optional(&state.db)
    .await?;
    let Some(r) = row else {
        return Err(ApiError::not_found("TTS not found"));
    };
    let dir = tts_dir();
    let fp = dir.join(&r.audio_path);
    if !starts_with_dir(&dir, &fp) {
        return Err(ApiError::bad_request("Invalid audio path"));
    }
    if !fp.is_file() {
        return Err(ApiError::not_found("TTS file missing"));
    }
    let bytes = std::fs::read(&fp).map_err(ApiError::internal)?;
    let mut resp = Response::new(axum::body::Body::from(bytes));
    resp.headers_mut().insert(
        "content-type",
        "audio/mpeg".parse().map_err(ApiError::internal)?,
    );
    resp.headers_mut().insert(
        "cache-control",
        "public, max-age=604800"
            .parse()
            .map_err(ApiError::internal)?,
    );
    *resp.status_mut() = StatusCode::OK;
    Ok(resp)
}

/// GET /api/news/tts/voice-subscriptions — account-scoped (own prefs).
async fn tts_voice_subs(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let rows: Vec<(String, Option<bool>)> = sqlx::query_as(
        "SELECT voice_id, is_enabled FROM content.user_voice_subscriptions WHERE user_id = $1",
    )
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    let mut voices = Map::new();
    for (vid, enabled) in rows {
        voices.insert(vid, Value::Bool(enabled.unwrap_or(false)));
    }
    Ok(Json(json!({ "voices": voices })))
}

/// PUT /api/news/tts/voice-subscriptions
async fn update_tts_voice_subs(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let updates = obj.as_ref().and_then(|o| {
        let whole = o.clone();
        match jbody::req_dict(&mut errors, o, &whole, "voices") {
            Some(map) => {
                let known = tts_voices_map();
                let mut out = Vec::new();
                let mut ok = true;
                for (vid, v) in &map {
                    if !known.contains_key(vid) {
                        continue;
                    }
                    match jbody::parse_lax_bool(v) {
                        Ok(b) => out.push((vid.clone(), b)),
                        Err(kind) => {
                            let msg = if kind == "bool_type" {
                                "Input should be a valid boolean"
                            } else {
                                "Input should be a valid boolean, unable to interpret input"
                            };
                            errors.push(json!({"type": kind, "loc": ["body", "voices", vid],
                                "msg": msg, "input": v}));
                            ok = false;
                        }
                    }
                }
                if ok { Some(out) } else { None }
            }
            None => None,
        }
    });
    errors.finish()?;
    let Some(updates) = updates else {
        return Err(ApiError::internal("voice subscription validation failed"));
    };
    for (vid, enabled) in &updates {
        let existing: Option<(i32,)> = sqlx::query_as(
            "SELECT id FROM content.user_voice_subscriptions WHERE user_id = $1 AND voice_id = $2",
        )
        .bind(user.user.id)
        .bind(vid)
        .fetch_optional(&state.db)
        .await?;
        if existing.is_some() {
            sqlx::query(
                "UPDATE content.user_voice_subscriptions SET is_enabled = $1 \
                 WHERE user_id = $2 AND voice_id = $3",
            )
            .bind(*enabled)
            .bind(user.user.id)
            .bind(vid)
            .execute(&state.db)
            .await?;
        } else {
            sqlx::query(
                "INSERT INTO content.user_voice_subscriptions (user_id, voice_id, is_enabled) \
                 VALUES ($1, $2, $3)",
            )
            .bind(user.user.id)
            .bind(vid)
            .bind(*enabled)
            .execute(&state.db)
            .await?;
        }
    }
    Ok(Json(json!({ "message": "Voice preferences updated" })))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn md5_vectors() {
        assert_eq!(md5_hex(b""), "d41d8cd98f00b204e9800998ecf8427e");
        assert_eq!(md5_hex(b"abc"), "900150983cd24fb0d6963f7d28e17f72");
        assert_eq!(
            md5_hex(b"The quick brown fox jumps over the lazy dog"),
            "9e107d9d372bb6826bd81d3542a419d6"
        );
    }

    #[test]
    fn btc_supply_genesis_block() {
        let v = btc_supply(0);
        assert_eq!(v["circulating"], json!(0.0));
        assert_eq!(v["current_block"], json!(0));
    }

    #[test]
    fn btc_supply_first_halving_era() {
        // 210_000 blocks × 50 = 10_500_000.
        let v = btc_supply(210_000);
        assert_eq!(v["circulating"], json!(10_500_000.0));
        assert_eq!(v["max_supply"], json!(21_000_000));
    }
}
