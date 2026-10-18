//! Golden parity: Rust market-metric fetchers vs outputs generated from the
//! Python implementation (parity/golden/gen_news_metrics.py). Recorded
//! upstream responses only; no network.

use std::collections::HashMap;

use chrono::{FixedOffset, NaiveDate};
use serde_json::Value;
use zenith::news_metrics::{Clock, Metric, RecordedHttp, fetch, save_cache};

fn metric(name: &str) -> Metric {
    match name {
        "fear_greed" => Metric::FearGreed,
        "block_height" => Metric::BlockHeight,
        "us_debt" => Metric::UsDebt,
        "btc_dominance" => Metric::BtcDominance,
        "altseason" => Metric::Altseason,
        "stablecoin_mcap" => Metric::StablecoinMcap,
        "mempool" => Metric::Mempool,
        "hash_rate" => Metric::HashRate,
        "lightning" => Metric::Lightning,
        "ath" => Metric::Ath,
        "btc_rsi" => Metric::BtcRsi,
        other => panic!("unknown metric {other}"),
    }
}

fn load() -> Vec<Value> {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/golden/news_metrics.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

#[tokio::test]
async fn fetchers_match_python_golden_cases() {
    let cases = load();
    assert!(cases.len() >= 70);
    // Same frozen clock as the generator (host TZ pinned to UTC there).
    let now = NaiveDate::from_ymd_opt(2026, 10, 12)
        .unwrap()
        .and_hms_micro_opt(12, 0, 0, 123_456)
        .unwrap();
    let clock = Clock {
        now,
        local: Some(FixedOffset::east_opt(0).unwrap()),
    };
    let dir = std::env::temp_dir().join(format!("zenith-golden-news-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let mut failures = Vec::new();
    for case in &cases {
        let name = case["name"].as_str().unwrap();
        let m = metric(case["metric"].as_str().unwrap());
        let responses: HashMap<String, (u16, String)> = case["responses"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(u, r)| {
                (
                    u.clone(),
                    (
                        r[0].as_u64().unwrap() as u16,
                        r[1].as_str().unwrap().to_string(),
                    ),
                )
            })
            .collect();
        let http = RecordedHttp::new(responses);
        let got = fetch(m, &http, clock).await;
        let urls: Vec<Value> = http
            .seen
            .lock()
            .unwrap()
            .iter()
            .map(|u| Value::String(u.clone()))
            .collect();
        if Value::Array(urls.clone()) != case["urls"] {
            failures.push(format!("{name}: urls {urls:?} != {}", case["urls"]));
        }
        let expected = &case["expected"];
        match (got, expected.get("error")) {
            (Err(_), Some(_)) => {}
            (Err(e), None) => failures.push(format!(
                "{name}: Rust errored {e:?}, Python gave {expected}"
            )),
            (Ok(f), Some(err)) => failures.push(format!(
                "{name}: Python raised {err}, Rust gave {:?}",
                f.cache
            )),
            (Ok(f), None) => {
                if f.cache != expected["cache"] {
                    failures.push(format!(
                        "{name}: cache {} != {}",
                        f.cache, expected["cache"]
                    ));
                }
                let snaps: Vec<Value> = f
                    .snapshots
                    .iter()
                    .map(|(n, v)| serde_json::json!([n, v]))
                    .collect();
                let want = expected["snapshots"].as_array().unwrap();
                let same = snaps.len() == want.len()
                    && snaps
                        .iter()
                        .zip(want)
                        .all(|(a, b)| a[0] == b[0] && a[1].as_f64() == b[1].as_f64());
                if !same {
                    failures.push(format!("{name}: snapshots {snaps:?} != {want:?}"));
                }
                // The cache file content parses back to Python's saved JSON.
                save_cache(&dir, m.cache_file(), &f.cache).unwrap();
                let text = std::fs::read_to_string(dir.join(m.cache_file())).unwrap();
                let reread: Value = serde_json::from_str(&text).unwrap();
                if reread != expected["cache"] {
                    failures.push(format!("{name}: cache file round-trip differs"));
                }
            }
        }
    }
    let _ = std::fs::remove_dir_all(&dir);
    assert!(
        failures.is_empty(),
        "{} golden failures:\n{}",
        failures.len(),
        failures.join("\n")
    );
}
