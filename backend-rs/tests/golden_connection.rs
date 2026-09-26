//! Golden parity for stream connection planning
//! (parity/stream/gen_connection_golden.py): alias plans, sharding, shard
//! reassignment, subscription messages and logical frame expansion.

use std::collections::{BTreeMap, BTreeSet};

use serde_json::{Value, json};
use zenith::stream::connection::{
    assign_logical_products_to_shards, build_product_subscription_plan,
    build_subscription_messages, channels_for_source, shard_logical_products, shard_products,
};
use zenith::stream::protocol::parse_message;

fn golden() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/stream/connection_golden.json.gz"
    );
    let file = std::fs::File::open(path).expect("golden fixture");
    serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).unwrap()
}

fn strings(v: &Value) -> Vec<String> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|s| s.as_str().unwrap().to_string())
        .collect()
}

fn outcome<T: serde::Serialize>(r: Result<T, String>) -> Value {
    match r {
        Ok(v) => json!({"ok": v}),
        Err(e) => json!({"error": e}),
    }
}

/// Same success value, or both failed (messages are Python's; compare exactly).
fn assert_outcome(ctx: &str, got: Value, want: &Value) {
    assert_eq!(&got, want, "{ctx}");
}

#[test]
fn plans_sharding_and_expansion_match_python() {
    let g = golden();
    let cases = g["cases"].as_array().unwrap();
    assert!(cases.len() >= 400);
    for (i, c) in cases.iter().enumerate() {
        let plan = build_product_subscription_plan(c["products"].as_array().unwrap());
        let map: Vec<Value> = plan
            .logical_to_transport
            .iter()
            .map(|(l, t)| json!([l, t]))
            .collect();
        assert_eq!(
            json!({"logical": plan.logical_products, "map": map}),
            c["plan"],
            "case {i}: plan"
        );

        let requested = strings(&c["requested"]);
        let allowed: Option<Vec<String>> = c["allowed"].as_array().map(|_| strings(&c["allowed"]));
        let transports = plan.transport_products(requested.iter().map(String::as_str));
        assert_eq!(
            json!(transports),
            c["transport_products"],
            "case {i}: transports"
        );
        let allowed_set = allowed.as_ref().map(|a| a.iter().cloned().collect());
        assert_eq!(
            json!(
                plan.logical_products_for(
                    transports.iter().map(String::as_str),
                    allowed_set.as_ref()
                )
            ),
            c["logical_products_for"],
            "case {i}: logical_products_for"
        );

        let count = c["shard_count"].as_u64().unwrap() as usize;
        assert_outcome(
            &format!("case {i}: shard_products"),
            outcome(shard_products(requested.iter().map(String::as_str), count)),
            &c["shard_products"],
        );
        assert_outcome(
            &format!("case {i}: shard_logical"),
            outcome(shard_logical_products(&plan, &requested, count)),
            &c["shard_logical"],
        );
        let current: BTreeMap<i64, BTreeSet<String>> = c["current_shards"]
            .as_array()
            .unwrap()
            .iter()
            .map(|s| (s[0].as_i64().unwrap(), strings(&s[1]).into_iter().collect()))
            .collect();
        let assigned = assign_logical_products_to_shards(&plan, &requested, &current).map(|m| {
            m.into_iter()
                .map(|(id, ps)| json!([id, ps]))
                .collect::<Vec<_>>()
        });
        assert_outcome(
            &format!("case {i}: assign"),
            outcome(assigned),
            &c["assign"],
        );

        for e in c["expanded"].as_array().unwrap() {
            let parsed = parse_message(e["raw"].as_str().unwrap()).unwrap();
            let m = plan.expand_message(&parsed, allowed.as_deref());
            let got = json!({
                "trades": m.trades.iter().map(|t| json!([t.product_id, t.trade_id])).collect::<Vec<_>>(),
                "tickers": m.tickers.iter().map(|t| &t.product_id).collect::<Vec<_>>(),
                "statuses": m.statuses.iter().map(|s| &s.product_id).collect::<Vec<_>>(),
                "subscriptions": m.subscriptions.iter().map(|(c, p)| json!([c, p])).collect::<Vec<_>>(),
                "heartbeat_trade_ids": m.heartbeat_trade_ids.iter().map(|(p, t)| json!([p, t])).collect::<Vec<_>>(),
            });
            assert_eq!(got, e["result"], "case {i}: expand {}", e["raw"]);
        }
    }
}

#[test]
fn subscription_messages_match_python() {
    let g = golden();
    let mut ok = 0;
    for (i, m) in g["messages"].as_array().unwrap().iter().enumerate() {
        let channels = strings(&m["channels"]);
        let channels: Vec<&str> = channels.iter().map(String::as_str).collect();
        let got = build_subscription_messages(
            &strings(&m["ids"]),
            m["chunk"].as_u64().unwrap() as usize,
            &channels,
            m["heartbeats"].as_bool().unwrap(),
            m["jwt"].as_str(),
        );
        ok += usize::from(got.is_ok());
        let want = if m.get("ok").is_some() {
            json!({"ok": m["ok"]})
        } else {
            json!({"error": m["error"]})
        };
        assert_outcome(&format!("message case {i}"), outcome(got), &want);
    }
    assert!(ok >= 150, "fixture shrank: {ok} successful plans");
}

#[test]
fn source_channels_match_python() {
    for c in golden()["channels"].as_array().unwrap() {
        let got = channels_for_source(c["shard"].as_i64().unwrap(), c["source"].as_i64().unwrap());
        let want = if c.get("ok").is_some() {
            json!({"ok": c["ok"]})
        } else {
            json!({"error": c["error"]})
        };
        assert_eq!(outcome(got), want, "{c}");
    }
}
