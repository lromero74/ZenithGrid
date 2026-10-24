use std::net::SocketAddr;

// musl's allocator keeps freed memory mapped (RSS stayed at ~440 MiB after a
// burst of large /api/positions/ responses); mimalloc returns it.
#[global_allocator]
static GLOBAL: mimalloc::MiMalloc = mimalloc::MiMalloc;
use std::path::PathBuf;
use std::sync::Arc;

use sqlx::postgres::PgPoolOptions;
use zenith::config::Settings;
use zenith::version::GitVersion;
use zenith::{AppState, app, pytime};

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env().unwrap_or_else(|_| "info".into()),
        )
        .init();

    // reqwest is built on `rustls-no-provider`, which panics in
    // Client::build() unless a crypto provider is installed process-wide.
    // Install ring once here so no code path (shadow stream, news routes)
    // can hit that panic. (Hit live on rust-0.9.3's first activation.)
    let _ = rustls::crypto::ring::default_provider().install_default();

    // `--check-env FILE`: print key names + value lengths only (never values),
    // for comparing this parser with python-dotenv on a real file.
    let args: Vec<String> = std::env::args().collect();
    if args.len() == 3 && args[1] == "--check-env" {
        let src = std::fs::read_to_string(&args[2])?;
        let (vars, skipped) = zenith::dotenv::parse(&src);
        for (k, v) in vars {
            println!("{k} {}", v.chars().count());
        }
        println!("skipped {skipped:?}");
        return Ok(());
    }

    // Same .env the Python backend reads (cwd = backend/ by convention).
    let env_file = std::env::var("ZENITH_ENV_FILE").unwrap_or_else(|_| ".env".into());
    let settings = Settings::load(Some(&env_file))?;
    let port: u16 = std::env::var("ZENITH_RS_PORT")
        .ok()
        .and_then(|p| p.parse().ok())
        .unwrap_or(8200);
    let host = std::env::var("ZENITH_RS_HOST").unwrap_or_else(|_| "127.0.0.1".into());
    let repo_root = std::env::var("ZENITH_REPO_ROOT")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from(".."));

    let brand_assets = zenith::brand::BrandAssets::from_settings(
        repo_root.clone(),
        &settings.branding_s3_bucket,
        &settings.branding_s3_prefix,
        &settings.branding_s3_region,
        &settings.aws_access_key_id,
        &settings.aws_secret_access_key,
    )
    .await?;
    let brand = brand_assets.load().await;

    let db = PgPoolOptions::new()
        .max_connections(zenith::db::DB_POOL_MAX_CONNECTIONS)
        .connect_lazy_with(zenith::db::connect_options(&settings.database_url)?);

    // server_resources.py queries SHOW max_connections once (fallback 25).
    let pg_max: i64 = sqlx::query_scalar("SHOW max_connections")
        .fetch_optional(&db)
        .await
        .ok()
        .flatten()
        .and_then(|v: String| v.parse().ok())
        .unwrap_or(25);
    let role = settings.process_role.clone();
    let email_config = zenith::email::EmailConfig::from_settings(&settings);
    let state = AppState {
        settings: Arc::new(settings),
        db,
        brand: Arc::new(brand),
        brand_assets: Arc::new(brand_assets),
        version: Arc::new(GitVersion::new(repo_root)),
        started_at: pytime::utcnow(),
        resource_plan: Arc::new(zenith::performance::ResourcePlan::compute(pg_max, &role)),
        mailer: Arc::new(zenith::email::SesMailer::new(
            email_config,
            zenith::email::ReqwestSesHttp::new(),
        )),
    };

    let addr: SocketAddr = format!("{host}:{port}").parse()?;
    let listener = tokio::net::TcpListener::bind(addr).await?;
    tracing::info!(
        "zenith-server listening on {addr} (role={})",
        state.settings.process_role
    );
    axum::serve(
        listener,
        app(state).into_make_service_with_connect_info::<SocketAddr>(),
    )
    .with_graceful_shutdown(async {
        let _ = tokio::signal::ctrl_c().await;
    })
    .await?;
    Ok(())
}
