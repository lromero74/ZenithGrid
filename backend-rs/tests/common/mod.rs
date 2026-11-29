//! Shared test helpers.
//!
//! Each integration test binary compiles this module but uses only some helpers.
#![allow(dead_code)]

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::process::{Child, Command, Stdio};
use std::time::Duration;

/// A throwaway redis-server on a free port, killed and reaped on drop.
pub struct Server {
    child: Child,
    pub port: u16,
    _dir: std::path::PathBuf,
}

impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
        let _ = std::fs::remove_dir_all(&self._dir);
    }
}

/// Pick a loopback port. The listener is dropped immediately, so the port
/// can be grabbed by another process before our child binds it — callers
/// must treat a spawn/readiness failure as "pick again", never as fatal.
fn pick_port() -> u16 {
    TcpListener::bind("127.0.0.1:0")
        .expect("bind loopback for a free port")
        .local_addr()
        .expect("bound port")
        .port()
}

/// A real RESP round-trip: `PING` must answer `+PONG`. A bare TCP connect
/// is not readiness — it succeeds before redis serves, and it succeeds
/// against whatever unrelated listener won a port race.
fn redis_ping_ok(port: u16) -> bool {
    let addr: std::net::SocketAddr = match format!("127.0.0.1:{port}").parse() {
        Ok(a) => a,
        Err(_) => return false,
    };
    let mut stream = match TcpStream::connect_timeout(&addr, Duration::from_secs(2)) {
        Ok(s) => s,
        Err(_) => return false,
    };
    if stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .is_err()
        || stream
            .set_write_timeout(Some(Duration::from_secs(2)))
            .is_err()
        || stream.write_all(b"*1\r\n$4\r\nPING\r\n").is_err()
    {
        return false;
    }
    // Fresh servers answer exactly `+PONG\r\n` (7 bytes); anything else
    // (a foreign listener, a half-open server) is not our redis.
    let mut reply = [0u8; 7];
    if stream.read_exact(&mut reply).is_err() {
        return false;
    }
    reply == *b"+PONG\r\n"
}

/// Wait until `child` serves PING on `port`, or it exits first (bind clash,
/// early crash) — the caller must pick a fresh port and retry.
fn wait_serving(child: &mut Child, port: u16) -> bool {
    for _ in 0..100 {
        // Exited before serving: the port was taken or the server crashed.
        if child.try_wait().ok().flatten().is_some() {
            return false;
        }
        if redis_ping_ok(port) {
            // Our child still holds the bind it answered on, so the PONG
            // came from it — not from a stranger on a raced port.
            return child.try_wait().ok().flatten().is_none();
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    false
}

fn spawn_redis(port: u16, dir: &std::path::Path) -> std::io::Result<Child> {
    Command::new("redis-server")
        .args([
            "--port",
            &port.to_string(),
            "--bind",
            "127.0.0.1",
            "--save",
            "",
            "--appendonly",
            "no",
        ])
        .arg("--dir")
        .arg(dir)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
}

pub fn start_redis() -> Server {
    // Port picks race parallel tests and binaries (bind-then-drop), and a
    // stale pick makes the child exit on bind. Retry the whole pick+spawn
    // with a fresh port instead of failing the test.
    for _ in 0..10 {
        let port = pick_port();
        let dir = std::env::temp_dir().join(format!("zenith-redis-{port}"));
        // A previous crashed run may have left the dir behind.
        let _ = std::fs::remove_dir_all(&dir);
        if std::fs::create_dir_all(&dir).is_err() {
            continue;
        }
        let mut child = match spawn_redis(port, &dir) {
            Ok(c) => c,
            Err(_) => {
                let _ = std::fs::remove_dir_all(&dir);
                continue;
            }
        };
        if wait_serving(&mut child, port) {
            // Owned by Server immediately so Drop kills and reaps it.
            return Server {
                child,
                port,
                _dir: dir,
            };
        }
        let _ = child.kill();
        let _ = child.wait();
        let _ = std::fs::remove_dir_all(&dir);
    }
    panic!(
        "redis-server did not start after retries (is redis-server on PATH? brew install redis)"
    );
}

/// A throwaway PostgreSQL cluster on a free loopback port, stopped and removed on drop.
/// Needs `initdb` and `pg_ctl` on PATH (brew install postgresql@16).
pub struct PgServer {
    dir: std::path::PathBuf,
    pub port: u16,
}

impl PgServer {
    /// Connection URL for the cluster's `postgres` maintenance database.
    pub fn url(&self) -> String {
        self.url_for("postgres")
    }

    /// Connection URL for a named database in this cluster.
    pub fn url_for(&self, database: &str) -> String {
        format!("postgresql://postgres@127.0.0.1:{}/{database}", self.port)
    }
}

impl Drop for PgServer {
    fn drop(&mut self) {
        let data = self.dir.join("data");
        let _ = Command::new("pg_ctl")
            .arg("-D")
            .arg(&data)
            .args(["stop", "-m", "immediate", "-w"])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

fn try_start_postgres_once() -> Option<PgServer> {
    let port = pick_port();
    let dir = std::env::temp_dir().join(format!("zenith-pg-{port}"));
    // A previous crashed run may have left the dir behind.
    let _ = std::fs::remove_dir_all(&dir);
    if std::fs::create_dir_all(&dir).is_err() {
        return None;
    }
    let data = dir.join("data");
    let ok =
        |s: std::io::Result<std::process::ExitStatus>| s.map(|st| st.success()).unwrap_or(false);
    // Owned by PgServer immediately so Drop stops and removes it on every path.
    let server = PgServer {
        dir: dir.clone(),
        port,
    };
    if !ok(Command::new("initdb")
        .arg("-D")
        .arg(&data)
        .args(["-U", "postgres", "-A", "trust", "-E", "UTF8"])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status())
    {
        return None;
    }
    // `pg_ctl -w start` itself waits for the server to accept connections,
    // so a returned success is real readiness. A stale port pick (raced by
    // a parallel cluster) makes this fail — the caller retries fresh.
    if !ok(Command::new("pg_ctl")
        .arg("-D")
        .arg(&data)
        .arg("-l")
        .arg(dir.join("log"))
        .arg("-o")
        .arg(format!(
            "-p {port} -h 127.0.0.1 -k {} -c fsync=off -c synchronous_commit=off",
            dir.display()
        ))
        .args(["-w", "start"])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status())
    {
        return None;
    }
    Some(server)
}

pub fn start_postgres() -> PgServer {
    // Port picks race parallel clusters (bind-then-drop, then a slow
    // initdb widens the window). Retry the whole pick+initdb+start with a
    // fresh port instead of failing the test.
    for _ in 0..3 {
        if let Some(server) = try_start_postgres_once() {
            return server;
        }
    }
    panic!(
        "postgres cluster did not start after retries (is initdb on PATH? brew install postgresql@16)"
    );
}
