//! Throwaway PostgreSQL 16 cluster for DB-backed tests.
//!
//! Mirrors parity/pgcluster.py: a temp-dir cluster with trust auth on a free
//! localhost port, schema loaded from parity/schema.sql (the exact production
//! schema dump). Stopped and reaped on drop; nothing leaves the machine.

use std::net::TcpListener;
use std::process::{Command, Stdio};

/// A throwaway PostgreSQL cluster seeded from `parity/schema.sql`.
pub struct PgCluster {
    /// Pool on database `zenith_state_loaders`.
    pub pool: sqlx::PgPool,
    data_dir: std::path::PathBuf,
    pg_ctl: std::path::PathBuf,
}

impl Drop for PgCluster {
    fn drop(&mut self) {
        let _ = std::process::Command::new(&self.pg_ctl)
            .arg("-D")
            .arg(&self.data_dir)
            .args(["-m", "immediate", "stop"])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        let _ = std::fs::remove_dir_all(&self.data_dir);
    }
}

/// Locate a PostgreSQL **16+** `initdb`. The parity schema dump is
/// `pg_dump 16.14` output and starts with the psql-16-only `\restrict`
/// meta-command, so an older psql would abort under `ON_ERROR_STOP` — hence
/// the version gate. Deliberately no bare-PATH fallback (the Homebrew default
/// here is 14): set `ZENITH_PG_BIN` to point at a 16+ bin dir instead.
fn pg_initdb() -> std::path::PathBuf {
    let mut dirs: Vec<std::path::PathBuf> = Vec::new();
    for var in ["ZENITH_PG_BIN", "PARITY_PG_BIN"] {
        if let Ok(d) = std::env::var(var)
            && !d.is_empty()
        {
            dirs.push(d.into());
        }
    }
    dirs.push("/opt/homebrew/opt/postgresql@16/bin".into());
    dirs.push("/usr/pgsql-16/bin".into());
    dirs.push("/usr/lib/postgresql/16/bin".into());
    for dir in &dirs {
        let candidate = dir.join("initdb");
        if candidate.is_file() {
            let out = std::process::Command::new(&candidate)
                .arg("--version")
                .output()
                .unwrap_or_else(|e| panic!("initdb --version: {e}"));
            let text = String::from_utf8_lossy(&out.stdout);
            let major: Option<u32> = text
                .split("PostgreSQL) ")
                .nth(1)
                .and_then(|rest| rest.split('.').next())
                .and_then(|maj| maj.parse().ok());
            assert!(
                major.is_some_and(|m| m >= 16),
                "PostgreSQL 16+ required to load parity/schema.sql, found: {text}"
            );
            return candidate;
        }
    }
    panic!("PostgreSQL 16+ initdb not found (set ZENITH_PG_BIN to its bin dir)");
}

fn pg_bin(dir: &std::path::Path, name: &str) -> std::path::PathBuf {
    let p = dir.join(name);
    assert!(p.is_file(), "missing PostgreSQL binary {p:?}");
    p
}

fn run_ok(cmd: &mut std::process::Command, what: &str) {
    let out = cmd.output().unwrap_or_else(|e| panic!("{what}: {e}"));
    assert!(
        out.status.success(),
        "{what} failed ({}): stdout={} stderr={}",
        out.status,
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    );
}

/// Start a throwaway cluster on a free port and load `parity/schema.sql`
/// (the production schema) into database `zenith_state_loaders`.
pub async fn start_postgres() -> PgCluster {
    let listener = TcpListener::bind("127.0.0.1:0").expect("free port");
    let port = listener.local_addr().expect("local_addr").port();
    drop(listener);

    let data_dir = std::env::temp_dir().join(format!("zenith-pg-{port}"));
    let _ = std::fs::remove_dir_all(&data_dir);
    std::fs::create_dir_all(&data_dir).expect("mkdir cluster dir");

    let initdb = pg_initdb();
    let bin_dir = initdb.parent().expect("initdb parent").to_path_buf();
    let pg_ctl = pg_bin(&bin_dir, "pg_ctl");
    let psql = pg_bin(&bin_dir, "psql");

    run_ok(
        Command::new(&initdb).args([
            "-D",
            data_dir.to_str().expect("utf8 dir"),
            "-U",
            "postgres",
            "--auth=trust",
            "-E",
            "UTF8",
            "--no-sync",
        ]),
        "initdb",
    );

    let socket = data_dir.display().to_string();
    let options = format!("-p {port} -k {socket} -c fsync=off -c listen_addresses=127.0.0.1");
    run_ok(
        Command::new(&pg_ctl)
            .arg("-D")
            .arg(&data_dir)
            .arg("-l")
            .arg(data_dir.join("postgres.log"))
            .args(["-w", "-o"])
            .arg(&options)
            .arg("start"),
        "pg_ctl start",
    );

    let port_arg = port.to_string();
    run_ok(
        Command::new(&psql).args([
            "-h",
            "127.0.0.1",
            "-p",
            &port_arg,
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "CREATE DATABASE zenith_state_loaders",
        ]),
        "CREATE DATABASE",
    );

    let schema = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../parity/schema.sql");
    run_ok(
        Command::new(&psql)
            .args([
                "-h",
                "127.0.0.1",
                "-p",
                &port_arg,
                "-U",
                "postgres",
                "-d",
                "zenith_state_loaders",
                "-v",
                "ON_ERROR_STOP=1",
                "-q",
                "-f",
            ])
            .arg(&schema),
        "load parity/schema.sql",
    );

    let url = format!("postgresql://postgres@127.0.0.1:{port}/zenith_state_loaders");
    let pool = sqlx::postgres::PgPoolOptions::new()
        .max_connections(5)
        .connect(&url)
        .await
        .unwrap_or_else(|e| panic!("connect to throwaway cluster: {e}"));

    PgCluster {
        pool,
        data_dir,
        pg_ctl,
    }
}
