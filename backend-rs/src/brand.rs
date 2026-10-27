//! Port of app/services/brand_service.py: branding/custom/brand.json, else
//! branding/template/brand.json, else built-in defaults, merged over the
//! defaults one level deep. Loaded once at startup (Python caches the first
//! load for the process lifetime).

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::{Context, anyhow};
use async_trait::async_trait;
use aws_credential_types::Credentials;
use aws_sdk_s3::Client;
use serde_json::{Map, Value, json};

const MAX_BRAND_ASSET_BYTES: usize = 5 * 1024 * 1024;
const MAX_BRAND_IMAGE_CACHE_BYTES: usize = 20 * 1024 * 1024;
const BRAND_IMAGE_CACHE_TTL: Duration = Duration::from_secs(300);
/// Bounded retry for a transient object-store blip at startup: a single
/// failed read must not pin the local fallback for the process lifetime.
/// Only `Unavailable` is retried (`NotFound` and unparseable `Ok` bytes
/// are definitive and fall through on the first attempt). S3-mapped
/// oversize bodies and non-`NoSuchKey` service errors arrive as
/// `Unavailable`, so they retry too — bounded and harmless by design.
/// Every attempt carries its own timeout, so a hung store cannot stall
/// startup past attempts × (timeout + backoff).
const MAX_BRAND_READ_ATTEMPTS: u32 = 3;
const BRAND_READ_RETRY_DELAY: Duration = Duration::from_millis(200);
const BRAND_READ_ATTEMPT_TIMEOUT: Duration = Duration::from_secs(5);

#[derive(Clone)]
pub struct BrandImage {
    pub bytes: Vec<u8>,
    pub content_type: &'static str,
}

#[derive(Debug, thiserror::Error)]
pub enum BrandObjectError {
    #[error("branding object not found")]
    NotFound,
    #[error("branding object storage unavailable: {0}")]
    Unavailable(#[source] anyhow::Error),
}

#[async_trait]
pub trait BrandObjectStore: Send + Sync {
    async fn get(&self, key: &str) -> Result<Vec<u8>, BrandObjectError>;
}

#[derive(Clone)]
pub struct BrandAssets {
    repo_root: PathBuf,
    prefix: String,
    object_store: Option<Arc<dyn BrandObjectStore>>,
    image_cache: Arc<std::sync::Mutex<HashMap<String, CachedImage>>>,
}

#[derive(Clone)]
struct CachedImage {
    image: BrandImage,
    cached_at: Instant,
}

impl BrandAssets {
    pub fn local(repo_root: PathBuf) -> Self {
        Self {
            repo_root,
            prefix: String::new(),
            object_store: None,
            image_cache: Arc::new(std::sync::Mutex::new(HashMap::new())),
        }
    }

    pub fn with_object_store(
        repo_root: PathBuf,
        prefix: String,
        object_store: Arc<dyn BrandObjectStore>,
    ) -> Self {
        Self {
            repo_root,
            prefix: normalize_prefix(&prefix),
            object_store: Some(object_store),
            image_cache: Arc::new(std::sync::Mutex::new(HashMap::new())),
        }
    }

    pub async fn from_settings(
        repo_root: PathBuf,
        bucket: &str,
        prefix: &str,
        region: &str,
        access_key_id: &str,
        secret_access_key: &str,
    ) -> anyhow::Result<Self> {
        if bucket.trim().is_empty() {
            return Ok(Self::local(repo_root));
        }
        let prefix = normalize_prefix_checked(prefix)?;
        let store =
            S3BrandObjectStore::new(bucket, region, access_key_id, secret_access_key).await?;
        Ok(Self {
            repo_root,
            prefix,
            object_store: Some(Arc::new(store)),
            image_cache: Arc::new(std::sync::Mutex::new(HashMap::new())),
        })
    }

    /// One logical read with bounded retries and a per-attempt timeout: a
    /// hung store resolves via the timeout (mapped to `Unavailable`, so it
    /// is retried like any transient blip). Only `Unavailable` is retried;
    /// `NotFound` and an `Ok` body that fails parse/size checks fall
    /// through to the local fallback on the first attempt.
    async fn get_with_retry(
        store: &Arc<dyn BrandObjectStore>,
        key: &str,
    ) -> Result<Vec<u8>, BrandObjectError> {
        let mut attempt: u32 = 0;
        loop {
            let outcome = tokio::time::timeout(BRAND_READ_ATTEMPT_TIMEOUT, store.get(key)).await;
            let outcome = match outcome {
                Ok(result) => result,
                Err(_elapsed) => Err(BrandObjectError::Unavailable(anyhow!(
                    "brand object read timed out"
                ))),
            };
            match outcome {
                Ok(bytes) => return Ok(bytes),
                Err(BrandObjectError::Unavailable(_)) if attempt + 1 < MAX_BRAND_READ_ATTEMPTS => {
                    attempt += 1;
                    tracing::debug!("brand object store unavailable (attempt {attempt}); retrying");
                    tokio::time::sleep(BRAND_READ_RETRY_DELAY).await;
                }
                Err(other) => return Err(other),
            }
        }
    }

    pub async fn load(&self) -> Value {
        let remote = if let Some(store) = &self.object_store {
            match Self::get_with_retry(store, &self.object_key("brand.json")).await {
                Ok(bytes) if bytes.len() <= MAX_BRAND_ASSET_BYTES => {
                    match serde_json::from_slice::<Value>(&bytes) {
                        Ok(value) if value.is_object() => Some(value),
                        Ok(_) => {
                            tracing::warn!(
                                "S3 brand.json must contain a JSON object; using local fallback"
                            );
                            None
                        }
                        Err(error) => {
                            tracing::warn!(
                                "S3 brand.json is invalid JSON; using local fallback: {error}"
                            );
                            None
                        }
                    }
                }
                Ok(_) => {
                    tracing::warn!(
                        "S3 brand.json exceeds the configured size limit; using local fallback"
                    );
                    None
                }
                Err(error) => {
                    tracing::warn!("Could not read S3 brand.json; using local fallback: {error:#}");
                    None
                }
            }
        } else {
            None
        };
        let local = || load_local_config(&self.repo_root);
        merge_defaults(remote.or_else(local).unwrap_or_else(|| {
            tracing::warn!("No brand.json found, using built-in defaults");
            defaults()
        }))
    }

    pub async fn image(&self, filename: &str) -> Result<Option<BrandImage>, BrandObjectError> {
        if !is_safe_filename(filename) {
            return Ok(None);
        }
        if image_mime(filename).is_none() {
            return Ok(None);
        };
        if let Some(image) = self.cached_image(filename) {
            return Ok(Some(image));
        }
        let Some(image) = self.load_image(filename).await? else {
            return Ok(None);
        };
        self.cache_image(filename, image.clone());
        Ok(Some(image))
    }

    async fn load_image(&self, filename: &str) -> Result<Option<BrandImage>, BrandObjectError> {
        let Some(content_type) = image_mime(filename) else {
            return Ok(None);
        };
        if let Some(store) = &self.object_store {
            let bytes = match store
                .get(&self.object_key(&format!("images/{filename}")))
                .await
            {
                Ok(bytes) => bytes,
                Err(BrandObjectError::NotFound) => return Ok(None),
                Err(error) => return Err(error),
            };
            if bytes.len() > MAX_BRAND_ASSET_BYTES {
                return Err(BrandObjectError::Unavailable(anyhow!(
                    "S3 brand image exceeds the configured size limit"
                )));
            }
            return Ok(Some(BrandImage {
                bytes,
                content_type,
            }));
        }
        Ok(local_image(&self.repo_root, filename))
    }

    fn cached_image(&self, filename: &str) -> Option<BrandImage> {
        let mut cache = self.image_cache.lock().ok()?;
        let now = Instant::now();
        cache.retain(|_, entry| now.duration_since(entry.cached_at) < BRAND_IMAGE_CACHE_TTL);
        cache.get(filename).map(|entry| entry.image.clone())
    }

    fn cache_image(&self, filename: &str, image: BrandImage) {
        let Ok(mut cache) = self.image_cache.lock() else {
            return;
        };
        let now = Instant::now();
        cache.retain(|_, entry| now.duration_since(entry.cached_at) < BRAND_IMAGE_CACHE_TTL);
        while cache.len() >= 4
            || cache
                .values()
                .map(|entry| entry.image.bytes.len())
                .sum::<usize>()
                + image.bytes.len()
                > MAX_BRAND_IMAGE_CACHE_BYTES
        {
            let Some(oldest) = cache
                .iter()
                .min_by_key(|(_, entry)| entry.cached_at)
                .map(|(key, _)| key.clone())
            else {
                break;
            };
            cache.remove(&oldest);
        }
        cache.insert(
            filename.to_string(),
            CachedImage {
                image,
                cached_at: now,
            },
        );
    }

    fn object_key(&self, filename: &str) -> String {
        if self.prefix.is_empty() {
            filename.to_string()
        } else {
            format!("{}/{filename}", self.prefix)
        }
    }
}

struct S3BrandObjectStore {
    client: Client,
    bucket: String,
}

impl S3BrandObjectStore {
    async fn new(
        bucket: &str,
        region: &str,
        access_key_id: &str,
        secret_access_key: &str,
    ) -> anyhow::Result<Self> {
        if access_key_id.is_empty() != secret_access_key.is_empty() {
            return Err(anyhow!(
                "both AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY must be set together"
            ));
        }
        let mut loader = aws_config::defaults(aws_config::BehaviorVersion::latest())
            .region(aws_config::Region::new(region.to_string()));
        if !access_key_id.is_empty() {
            loader = loader.credentials_provider(Credentials::new(
                access_key_id,
                secret_access_key,
                None,
                None,
                "zenithgrid-brand-settings",
            ));
        }
        let shared_config = loader.load().await;
        Ok(Self {
            client: Client::new(&shared_config),
            bucket: bucket.to_string(),
        })
    }
}

#[async_trait]
impl BrandObjectStore for S3BrandObjectStore {
    async fn get(&self, key: &str) -> Result<Vec<u8>, BrandObjectError> {
        let response = self
            .client
            .get_object()
            .bucket(&self.bucket)
            .key(key)
            .send()
            .await
            .map_err(|error| {
                if error
                    .as_service_error()
                    .is_some_and(|service_error| service_error.is_no_such_key())
                {
                    BrandObjectError::NotFound
                } else {
                    BrandObjectError::Unavailable(
                        anyhow!(error).context(format!("reading private S3 branding object {key}")),
                    )
                }
            })?;
        if response
            .content_length()
            .is_some_and(|length| length < 0 || length as usize > MAX_BRAND_ASSET_BYTES)
        {
            return Err(BrandObjectError::Unavailable(anyhow!(
                "S3 brand asset exceeds the configured size limit"
            )));
        }
        let bytes = response
            .body
            .collect()
            .await
            .context("reading S3 branding object body")
            .map_err(BrandObjectError::Unavailable)?
            .into_bytes();
        if bytes.len() > MAX_BRAND_ASSET_BYTES {
            return Err(BrandObjectError::Unavailable(anyhow!(
                "S3 brand asset exceeds the configured size limit"
            )));
        }
        Ok(bytes.to_vec())
    }
}

fn normalize_prefix(prefix: &str) -> String {
    prefix.trim_matches('/').to_string()
}

fn normalize_prefix_checked(prefix: &str) -> anyhow::Result<String> {
    let prefix = normalize_prefix(prefix);
    if prefix.is_empty() {
        return Ok(prefix);
    }
    if prefix.split('/').any(|part| {
        part.is_empty()
            || part == "."
            || part == ".."
            || !part
                .chars()
                .all(|ch| ch.is_ascii_alphanumeric() || "-_.".contains(ch))
    }) {
        return Err(anyhow!(
            "ZENITH_BRANDING_S3_PREFIX contains an invalid path segment"
        ));
    }
    Ok(prefix)
}

pub fn is_safe_filename(filename: &str) -> bool {
    !filename.is_empty()
        && !filename.contains('/')
        && !filename.contains('\\')
        && !filename.contains("..")
}

fn image_mime(filename: &str) -> Option<&'static str> {
    let (stem, suffix) = filename.rsplit_once('.')?;
    if stem.is_empty() {
        return None;
    }
    let extension = suffix.to_ascii_lowercase();
    match extension.as_str() {
        "gif" => Some("image/gif"),
        "ico" => Some("image/x-icon"),
        "jpeg" => Some("image/jpeg"),
        "jpg" => Some("image/jpeg"),
        "png" => Some("image/png"),
        "svg" => Some("image/svg+xml"),
        "webp" => Some("image/webp"),
        _ => None,
    }
}

fn local_image(repo_root: &Path, filename: &str) -> Option<BrandImage> {
    let images_dir = local_images_dir(repo_root);
    let resolved_root = images_dir.canonicalize().ok()?;
    let resolved = resolved_root.join(filename).canonicalize().ok()?;
    if !resolved.starts_with(&resolved_root) || !resolved.is_file() {
        return None;
    }
    let bytes = std::fs::read(resolved).ok()?;
    let content_type = image_mime(filename)?;
    (bytes.len() <= MAX_BRAND_ASSET_BYTES).then_some(BrandImage {
        bytes,
        content_type,
    })
}

fn local_images_dir(repo_root: &Path) -> PathBuf {
    let custom = repo_root.join("branding/custom/images");
    if custom.is_dir()
        && std::fs::read_dir(&custom).is_ok_and(|mut entries| entries.next().is_some())
    {
        custom
    } else {
        repo_root.join("branding/template/images")
    }
}

fn load_local_config(repo_root: &Path) -> Option<Value> {
    load_json(&repo_root.join("branding/custom/brand.json"))
        .or_else(|| load_json(&repo_root.join("branding/template/brand.json")))
}

fn merge_defaults(config: Value) -> Value {
    let mut merged: Map<String, Value> = defaults().as_object().cloned().unwrap_or_default();
    if let Value::Object(cfg) = config {
        for (key, value) in cfg {
            match (merged.get(&key), &value) {
                (Some(Value::Object(base)), Value::Object(over)) => {
                    let mut m = base.clone();
                    for (k, v) in over {
                        m.insert(k.clone(), v.clone());
                    }
                    merged.insert(key, Value::Object(m));
                }
                _ => {
                    merged.insert(key, value);
                }
            }
        }
    }
    Value::Object(merged)
}

fn defaults() -> Value {
    json!({
        "name": "Zenith Grid",
        "shortName": "Zenith Grid",
        "tagline": "Multi-Strategy Trading Platform",
        "loginTitle": "Zenith Grid",
        "loginTagline": "Multi-Strategy Trading Platform",
        "company": "",
        "companyLine": "",
        "copyright": "Zenith Grid",
        "defaultTheme": "classic",
        "colors": {"primary": "#3b82f6", "primaryHover": "#2563eb"},
        "images": {"loginBackground": ""},
    })
}

fn load_json(path: &Path) -> Option<Value> {
    if !path.is_file() {
        return None;
    }
    let text = std::fs::read_to_string(path).ok()?;
    match serde_json::from_str::<Value>(&text) {
        Ok(v) => Some(v),
        Err(e) => {
            tracing::warn!("Failed to read {}: {e}", path.display());
            None
        }
    }
}

#[cfg(test)]
mod s3_tests {
    use std::collections::HashMap;
    use std::sync::{
        Arc,
        atomic::{AtomicUsize, Ordering},
    };

    use async_trait::async_trait;

    use super::{BrandAssets, BrandObjectError, BrandObjectStore, normalize_prefix_checked};

    #[test]
    fn prefix_validation_allows_bucket_root_but_rejects_traversal() {
        assert_eq!(normalize_prefix_checked("").unwrap(), "");
        assert_eq!(
            normalize_prefix_checked("/tenant/brand/").unwrap(),
            "tenant/brand"
        );
        assert!(normalize_prefix_checked("tenant/../private").is_err());
    }

    #[test]
    fn filename_validation_matches_python_router_shapes() {
        assert!(!super::is_safe_filename(""));
        assert!(!super::is_safe_filename("nested/logo.png"));
        assert!(!super::is_safe_filename("nested\\logo.png"));
        assert!(!super::is_safe_filename("x..y"));
        assert!(super::is_safe_filename("logo space.png"));
        assert!(super::is_safe_filename("café.png"));
        assert!(super::is_safe_filename(&format!("{}.png", "x".repeat(300))));
    }

    #[test]
    fn hidden_filename_extension_matches_python_path_suffix() {
        assert_eq!(super::image_mime(".jpg"), None);
    }

    struct MemoryStore(HashMap<String, Vec<u8>>);

    #[async_trait]
    impl BrandObjectStore for MemoryStore {
        async fn get(&self, key: &str) -> Result<Vec<u8>, BrandObjectError> {
            self.0.get(key).cloned().ok_or(BrandObjectError::NotFound)
        }
    }

    fn test_assets(root: &std::path::Path, objects: HashMap<String, Vec<u8>>) -> BrandAssets {
        BrandAssets::with_object_store(
            root.to_path_buf(),
            "tenant/brand".to_string(),
            Arc::new(MemoryStore(objects)),
        )
    }

    #[tokio::test]
    async fn s3_brand_config_overrides_local_and_merges_defaults() {
        let root = tempfile::tempdir().unwrap();
        let local = root.path().join("branding/custom");
        std::fs::create_dir_all(&local).unwrap();
        std::fs::write(local.join("brand.json"), r#"{"shortName":"Local"}"#).unwrap();
        let objects = HashMap::from([(
            "tenant/brand/brand.json".to_string(),
            br#"{"shortName":"S3 Brand"}"#.to_vec(),
        )]);

        let brand = test_assets(root.path(), objects).load().await;

        assert_eq!(brand["shortName"], "S3 Brand");
        assert_eq!(brand["name"], "Zenith Grid");
    }

    #[tokio::test]
    async fn invalid_s3_brand_config_falls_back_to_local_config() {
        let root = tempfile::tempdir().unwrap();
        let local = root.path().join("branding/custom");
        std::fs::create_dir_all(&local).unwrap();
        std::fs::write(local.join("brand.json"), r#"{"shortName":"Local"}"#).unwrap();
        let objects = HashMap::from([(
            "tenant/brand/brand.json".to_string(),
            br#"["not", "a", "brand object"]"#.to_vec(),
        )]);

        let brand = test_assets(root.path(), objects).load().await;

        assert_eq!(brand["shortName"], "Local");
    }

    #[tokio::test]
    async fn empty_bucket_keeps_local_branding_enabled() {
        let root = tempfile::tempdir().unwrap();
        let local = root.path().join("branding/custom");
        std::fs::create_dir_all(&local).unwrap();
        std::fs::write(local.join("brand.json"), r#"{"shortName":"Local"}"#).unwrap();

        let assets = BrandAssets::from_settings(root.path().to_path_buf(), "", "", "", "", "")
            .await
            .unwrap();

        assert_eq!(assets.load().await["shortName"], "Local");
    }

    #[tokio::test]
    async fn partial_explicit_aws_credentials_fail_closed() {
        let root = tempfile::tempdir().unwrap();

        let result = BrandAssets::from_settings(
            root.path().to_path_buf(),
            "private-brand-bucket",
            "tenant/brand",
            "us-east-1",
            "AKIAEXAMPLE",
            "",
        )
        .await;

        assert!(result.is_err());
    }

    #[tokio::test]
    async fn s3_image_is_served_before_same_named_local_image() {
        let root = tempfile::tempdir().unwrap();
        let local = root.path().join("branding/custom/images");
        std::fs::create_dir_all(&local).unwrap();
        std::fs::write(local.join("hero.jpg"), b"local image").unwrap();
        let objects = HashMap::from([(
            "tenant/brand/images/hero.jpg".to_string(),
            b"s3 image".to_vec(),
        )]);

        let image = test_assets(root.path(), objects)
            .image("hero.jpg")
            .await
            .unwrap()
            .unwrap();

        assert_eq!(image.bytes, b"s3 image");
        assert_eq!(image.content_type, "image/jpeg");
    }

    #[tokio::test]
    async fn local_mode_serves_local_image() {
        let root = tempfile::tempdir().unwrap();
        let local = root.path().join("branding/custom/images");
        std::fs::create_dir_all(&local).unwrap();
        std::fs::write(local.join("hero.jpg"), b"local image").unwrap();

        let image = BrandAssets::local(root.path().to_path_buf())
            .image("hero.jpg")
            .await
            .unwrap()
            .unwrap();

        assert_eq!(image.bytes, b"local image");
    }

    #[tokio::test]
    async fn missing_s3_image_does_not_fall_back_to_local_file() {
        let root = tempfile::tempdir().unwrap();
        let local = root.path().join("branding/custom/images");
        std::fs::create_dir_all(&local).unwrap();
        std::fs::write(local.join("hero.jpg"), b"local image").unwrap();

        let image = test_assets(root.path(), HashMap::new())
            .image("hero.jpg")
            .await;

        assert!(matches!(image, Ok(None)));
    }

    struct FailingStore;

    #[async_trait]
    impl BrandObjectStore for FailingStore {
        async fn get(&self, _key: &str) -> Result<Vec<u8>, BrandObjectError> {
            Err(BrandObjectError::Unavailable(anyhow::anyhow!(
                "S3 unavailable"
            )))
        }
    }

    #[tokio::test]
    async fn s3_image_storage_error_is_not_treated_as_missing() {
        let root = tempfile::tempdir().unwrap();
        let assets = BrandAssets::with_object_store(
            root.path().to_path_buf(),
            "brand".into(),
            Arc::new(FailingStore),
        );

        assert!(matches!(
            assets.image("hero.jpg").await,
            Err(BrandObjectError::Unavailable(_))
        ));
    }

    #[tokio::test]
    async fn image_lookup_rejects_path_traversal() {
        let root = tempfile::tempdir().unwrap();
        let assets = test_assets(root.path(), HashMap::new());

        assert!(matches!(assets.image("../secret.png").await, Ok(None)));
        assert!(matches!(assets.image("folder/logo.png").await, Ok(None)));
    }

    struct CountingStore {
        reads: Arc<AtomicUsize>,
    }

    #[async_trait]
    impl BrandObjectStore for CountingStore {
        async fn get(&self, _key: &str) -> Result<Vec<u8>, BrandObjectError> {
            self.reads.fetch_add(1, Ordering::SeqCst);
            Ok(b"cached image".to_vec())
        }
    }

    #[tokio::test]
    async fn repeated_image_reads_use_bounded_process_cache() {
        let root = tempfile::tempdir().unwrap();
        let reads = Arc::new(AtomicUsize::new(0));
        let assets = BrandAssets::with_object_store(
            root.path().to_path_buf(),
            "brand".into(),
            Arc::new(CountingStore {
                reads: reads.clone(),
            }),
        );

        assets.image("hero.jpg").await.unwrap();
        assets.image("hero.jpg").await.unwrap();

        assert_eq!(reads.load(Ordering::SeqCst), 1);
    }

    #[tokio::test]
    async fn unsupported_image_extension_is_rejected_before_object_store_read() {
        let root = tempfile::tempdir().unwrap();
        let reads = Arc::new(AtomicUsize::new(0));
        let assets = BrandAssets::with_object_store(
            root.path().to_path_buf(),
            "brand".into(),
            Arc::new(CountingStore {
                reads: reads.clone(),
            }),
        );

        assert!(matches!(assets.image("notes.txt").await, Ok(None)));
        assert_eq!(reads.load(Ordering::SeqCst), 0);
    }
}

#[cfg(test)]
mod brand_retry_tests {
    use std::sync::{
        Arc,
        atomic::{AtomicUsize, Ordering},
    };

    use async_trait::async_trait;

    use super::{BrandAssets, BrandObjectError, BrandObjectStore};

    /// Fails the first `failures` reads with an `Unavailable` error carrying
    /// `error_message`, then serves `payload`.
    struct FlakyStore {
        failures_left: Arc<AtomicUsize>,
        payload: Vec<u8>,
        reads: Arc<AtomicUsize>,
        error_message: String,
    }

    #[async_trait]
    impl BrandObjectStore for FlakyStore {
        async fn get(&self, _key: &str) -> Result<Vec<u8>, BrandObjectError> {
            self.reads.fetch_add(1, Ordering::SeqCst);
            if self.failures_left.fetch_sub(1, Ordering::SeqCst) > 0 {
                return Err(BrandObjectError::Unavailable(anyhow::anyhow!(
                    "{}",
                    self.error_message
                )));
            }
            Ok(self.payload.clone())
        }
    }

    /// Always fails transiently: the load must give up after exactly
    /// MAX_BRAND_READ_ATTEMPTS reads and serve the local fallback —
    /// a persistent outage must not stall startup, nor retry forever.
    #[tokio::test]
    async fn persistent_outage_falls_back_after_bounded_attempts() {
        let root = tempfile::tempdir().unwrap();
        let local = root.path().join("branding/custom");
        std::fs::create_dir_all(&local).unwrap();
        std::fs::write(local.join("brand.json"), r#"{"shortName":"Local"}"#).unwrap();
        let reads = Arc::new(AtomicUsize::new(0));
        let assets = BrandAssets::with_object_store(
            root.path().to_path_buf(),
            "tenant/brand".to_string(),
            Arc::new(FlakyStore {
                failures_left: Arc::new(AtomicUsize::new(1000)),
                payload: br#"{"shortName":"S3 Brand"}"#.to_vec(),
                reads: reads.clone(),
                error_message: "transient S3 blip".to_string(),
            }),
        );

        let brand = assets.load().await;

        assert_eq!(brand["shortName"], "Local");
        assert_eq!(reads.load(Ordering::SeqCst), 3);
    }

    /// Never resolves: without a per-attempt timeout the load would hang
    /// past any retry budget. The paused clock makes the bound observable:
    /// 3 attempts × (5s timeout + 200ms backoff) of virtual time, then the
    /// local fallback — fast in real time.
    struct NeverReturns;

    #[async_trait]
    impl BrandObjectStore for NeverReturns {
        async fn get(&self, _key: &str) -> Result<Vec<u8>, BrandObjectError> {
            std::future::pending().await
        }
    }

    #[tokio::test(start_paused = true)]
    async fn hung_store_cannot_stall_startup() {
        // Paused clock (auto-advancing): a store that never returns must
        // still resolve to the local fallback in bounded virtual time —
        // fast in real time. Without a per-attempt timeout the load never
        // finishes and this test hangs (run it under a shell timeout to
        // see the RED).
        let root = tempfile::tempdir().unwrap();
        let assets = local_fallback_assets(root.path(), Arc::new(NeverReturns));
        let start = tokio::time::Instant::now();
        let brand = assets.load().await;
        let elapsed = start.elapsed();
        assert_eq!(brand["shortName"], "Local");
        assert!(
            elapsed <= super::BRAND_READ_RETRY_DELAY * 3 + super::BRAND_READ_ATTEMPT_TIMEOUT * 3,
            "load must be time-bounded, took {elapsed:?}"
        );
    }

    /// S3 maps oversize bodies and non-NoSuchKey service errors to
    /// `Unavailable`, so they are retried like any transient blip (bounded,
    /// by design — not first-attempt definitive). Pins that intent: an
    /// `Unavailable` "too large" fails the load only after exactly 3 reads.
    #[tokio::test]
    async fn unavailable_size_error_is_retried_not_definitive() {
        let root = tempfile::tempdir().unwrap();
        let reads = Arc::new(AtomicUsize::new(0));
        let assets = local_fallback_assets(
            root.path(),
            Arc::new(FlakyStore {
                failures_left: Arc::new(AtomicUsize::new(1000)),
                payload: Vec::new(),
                reads: reads.clone(),
                // The exact message the real store emits for oversize
                // bodies (see S3BrandObjectStore::get).
                error_message: "S3 brand asset exceeds the configured size limit".to_string(),
            }),
        );
        let brand = assets.load().await;
        assert_eq!(brand["shortName"], "Local");
        assert_eq!(reads.load(Ordering::SeqCst), 3);
    }

    /// Counts reads and always reports the object missing: a definitive
    /// `NotFound` must fall through on the first attempt, never retry.
    struct AlwaysMissing {
        reads: Arc<AtomicUsize>,
    }

    #[async_trait]
    impl BrandObjectStore for AlwaysMissing {
        async fn get(&self, _key: &str) -> Result<Vec<u8>, BrandObjectError> {
            self.reads.fetch_add(1, Ordering::SeqCst);
            Err(BrandObjectError::NotFound)
        }
    }

    /// Counts reads and always serves bytes: invalid JSON is definitive,
    /// so it must fall through on the first attempt, never retry.
    struct CountingBytes {
        reads: Arc<AtomicUsize>,
        payload: Vec<u8>,
    }

    #[async_trait]
    impl BrandObjectStore for CountingBytes {
        async fn get(&self, _key: &str) -> Result<Vec<u8>, BrandObjectError> {
            self.reads.fetch_add(1, Ordering::SeqCst);
            Ok(self.payload.clone())
        }
    }

    fn local_fallback_assets(
        root: &std::path::Path,
        store: Arc<dyn BrandObjectStore>,
    ) -> BrandAssets {
        let local = root.join("branding/custom");
        std::fs::create_dir_all(&local).unwrap();
        std::fs::write(local.join("brand.json"), r#"{"shortName":"Local"}"#).unwrap();
        BrandAssets::with_object_store(root.to_path_buf(), "tenant/brand".to_string(), store)
    }

    #[tokio::test]
    async fn definitive_errors_are_never_retried() {
        // Only these are definitive: a missing object (`NotFound`) and
        // bytes that arrive intact but fail to parse. Each must fall
        // through to the local fallback on the first attempt (reads == 1).
        // S3-mapped oversize/service errors arrive as `Unavailable` and
        // ARE retried (bounded) — see
        // unavailable_size_error_is_retried_not_definitive.
        let missing_reads = Arc::new(AtomicUsize::new(0));
        let bad_json_reads = Arc::new(AtomicUsize::new(0));
        let cases: [(&str, Arc<dyn BrandObjectStore>, Arc<AtomicUsize>); 2] = [
            (
                "missing object",
                Arc::new(AlwaysMissing {
                    reads: missing_reads.clone(),
                }),
                missing_reads.clone(),
            ),
            (
                "invalid json",
                Arc::new(CountingBytes {
                    reads: bad_json_reads.clone(),
                    payload: br#"["not", "a", "brand object"]"#.to_vec(),
                }),
                bad_json_reads.clone(),
            ),
        ];
        for (tag, store, reads) in cases {
            let root = tempfile::tempdir().unwrap();
            let assets = local_fallback_assets(root.path(), store);
            let brand = assets.load().await;
            assert_eq!(brand["shortName"], "Local", "{tag}");
            assert_eq!(reads.load(Ordering::SeqCst), 1, "{tag}");
        }
    }

    #[tokio::test]
    async fn transient_s3_failure_is_retried_before_fallback() {
        let root = tempfile::tempdir().unwrap();
        let local = root.path().join("branding/custom");
        std::fs::create_dir_all(&local).unwrap();
        std::fs::write(local.join("brand.json"), r#"{"shortName":"Local"}"#).unwrap();
        let reads = Arc::new(AtomicUsize::new(0));
        let failures = Arc::new(AtomicUsize::new(1));
        let assets = BrandAssets::with_object_store(
            root.path().to_path_buf(),
            "tenant/brand".to_string(),
            Arc::new(FlakyStore {
                failures_left: failures,
                payload: br#"{"shortName":"S3 Brand"}"#.to_vec(),
                reads: reads.clone(),
                error_message: "transient S3 blip".to_string(),
            }),
        );

        let brand = assets.load().await;

        assert_eq!(brand["shortName"], "S3 Brand");
        assert_eq!(reads.load(Ordering::SeqCst), 2);
    }
}
