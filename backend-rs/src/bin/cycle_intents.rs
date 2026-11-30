//! Dev-only harness entry for the read-only cycle runner.
//!
//! Reads recorded inputs as JSON and prints intent reports as JSON. Never
//! called by the server; exists so the Python comparator harness can run
//! the exact Rust evaluation on recorded states.
//!
//! Usage: cycle-intents --snapshots <file> --market <file>
//! Exit 0 with {"reports": [...]} on success, exit 3 with {"error": ...}
//! when the tick is refused (e.g. a non-paper account).

use std::path::PathBuf;
use zenith::cycle_runner::{CycleMarket, intents_json, run_cycle};
use zenith::trader_state_loaders::CycleSnapshot;

fn usage() -> ! {
    eprintln!("usage: cycle-intents --snapshots <file> --market <file>");
    std::process::exit(2);
}

#[allow(clippy::print_stdout)]
fn main() {
    let mut snapshots_path: Option<PathBuf> = None;
    let mut market_path: Option<PathBuf> = None;
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--snapshots" => snapshots_path = args.next().map(PathBuf::from),
            "--market" => market_path = args.next().map(PathBuf::from),
            _ => usage(),
        }
    }
    let (snapshots_path, market_path) = match (snapshots_path, market_path) {
        (Some(s), Some(m)) => (s, m),
        _ => usage(),
    };
    let snapshots_body = match std::fs::read_to_string(&snapshots_path) {
        Ok(body) => body,
        Err(error) => {
            println!(
                "{}",
                serde_json::json!({"error": format!("unreadable snapshots file: {error}")})
            );
            std::process::exit(3);
        }
    };
    let snapshots: Vec<CycleSnapshot> = match serde_json::from_str(&snapshots_body) {
        Ok(snapshots) => snapshots,
        Err(error) => {
            println!(
                "{}",
                serde_json::json!({"error": format!("invalid snapshots JSON: {error}")})
            );
            std::process::exit(3);
        }
    };
    let market_body = match std::fs::read_to_string(&market_path) {
        Ok(body) => body,
        Err(error) => {
            println!(
                "{}",
                serde_json::json!({"error": format!("unreadable market file: {error}")})
            );
            std::process::exit(3);
        }
    };
    let market: CycleMarket = match serde_json::from_str(&market_body) {
        Ok(market) => market,
        Err(error) => {
            println!(
                "{}",
                serde_json::json!({"error": format!("invalid market JSON: {error}")})
            );
            std::process::exit(3);
        }
    };
    match run_cycle(&snapshots, &market) {
        Ok(reports) => {
            let out: Vec<serde_json::Value> = reports
                .iter()
                .map(|report| {
                    serde_json::json!({
                        "account_id": report.account_id,
                        "intents": intents_json(report),
                        "log": report.log,
                    })
                })
                .collect();
            println!("{}", serde_json::json!({"reports": out}));
        }
        Err(error) => {
            println!("{}", serde_json::json!({"error": error.to_string()}));
            std::process::exit(3);
        }
    }
}
