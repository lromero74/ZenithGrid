//! Python-oracle coverage for the pure entry/exit intent router.

use serde_json::{Map, Value};
use zenith::engine::strategy::intent::{
    PositionScope, ScopedPosition, TraderIntent, evaluate_intent, evaluate_scoped_intent,
    select_scoped_position,
};
use zenith::engine::strategy::types::{DecisionConfig, Position};

fn oracle() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/golden/strategy_decisions.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn case(golden: &Value, phase: &str, index: usize) -> Value {
    golden[phase][index].clone()
}

fn config(golden: &Value, c: &Value) -> DecisionConfig {
    let idx = c["config"].as_u64().unwrap() as usize;
    DecisionConfig::from_config(golden["configs"][idx].as_object().unwrap()).unwrap()
}

fn position(golden: &Value, c: &Value) -> Option<Position> {
    match &c["position"] {
        Value::Null => None,
        idx => {
            Some(Position::from_json(&golden["positions"][idx.as_u64().unwrap() as usize]).unwrap())
        }
    }
}

fn map(v: &Value) -> Map<String, Value> {
    v.as_object().unwrap().clone()
}

fn evaluate(golden: &Value, c: &Value) -> zenith::engine::pyconfig::PyResult<TraderIntent> {
    let cfg = config(golden, c);
    let mut signal = map(&c["signal_data"]);
    let mut pos = position(golden, c);
    let inputs = c["inputs"].as_object().cloned().unwrap_or_default();
    evaluate_intent(
        &cfg,
        &mut signal,
        pos.as_mut(),
        c["balance"].as_f64().unwrap_or_default(),
        &inputs,
        c["current_price"].as_f64().unwrap_or_default(),
        c["now_epoch"].as_f64().unwrap_or_default(),
    )
}

#[test]
fn no_position_dispatches_successful_entry_as_buy() {
    let g = oracle();
    let c = case(&g, "should_buy", 0);
    let result = evaluate(&g, &c).unwrap();
    match result {
        TraderIntent::Buy { amount, reason } => {
            assert_eq!(
                amount.to_bits(),
                c["expected"][1].as_f64().unwrap().to_bits()
            );
            assert_eq!(reason, c["expected"][2].as_str().unwrap());
        }
        other => panic!("expected buy intent, got {other:?}"),
    }
}

#[test]
fn open_position_dispatches_exit_as_sell() {
    let g = oracle();
    let c = case(&g, "should_sell", 8);
    match evaluate(&g, &c).unwrap() {
        TraderIntent::Sell { reason } => assert_eq!(reason, c["expected"][1].as_str().unwrap()),
        other => panic!("expected sell intent, got {other:?}"),
    }
}

#[test]
fn open_position_without_dca_executes_exit_evaluation() {
    let g = oracle();
    let c = case(&g, "should_sell", 8);
    match evaluate(&g, &c).unwrap() {
        TraderIntent::Sell { reason } => assert_eq!(reason, c["expected"][1].as_str().unwrap()),
        other => panic!("expected sell after DCA did not execute, got {other:?}"),
    }
}

#[test]
fn open_position_without_exit_condition_dispatches_hold() {
    let g = oracle();
    let c = case(&g, "should_sell", 0);
    let expected = c["expected"][1].as_str().unwrap();
    match evaluate(&g, &c).unwrap() {
        TraderIntent::Hold { reason } => assert_eq!(reason, expected),
        other => panic!("expected hold intent, got {other:?}"),
    }
}

#[test]
fn refused_entry_dispatches_no_action() {
    let g = oracle();
    let c = case(&g, "should_buy", 2);
    match evaluate(&g, &c).unwrap() {
        TraderIntent::NoAction { reason } => assert_eq!(reason, c["expected"][2].as_str().unwrap()),
        other => panic!("expected no-action intent, got {other:?}"),
    }
}

#[test]
fn exit_evaluation_error_is_preserved() {
    let g = oracle();
    let c = case(&g, "should_sell", 60);
    assert!(evaluate(&g, &c).is_err());
}

#[test]
fn open_position_dispatches_python_oracle_dca_before_exit() {
    let g = oracle();
    // Python's fixed-USD oracle case has a configured base order of $25 but an
    // actually recorded base trade of $10. Its scaled three-order cascade is
    // $87.50; dispatch must preserve that DCA buy even when balance is ample.
    let c = case(&g, "should_buy", 39);
    match evaluate(&g, &c).unwrap() {
        TraderIntent::Buy { amount, reason } => {
            assert_eq!(
                amount.to_bits(),
                c["expected"][1].as_f64().unwrap().to_bits()
            );
            assert_eq!(reason, c["expected"][2].as_str().unwrap());
        }
        other => panic!("expected DCA buy before exit evaluation, got {other:?}"),
    }
}

#[test]
fn scoped_selection_ignores_other_accounts_and_closed_positions() {
    let mut rows = vec![
        ScopedPosition {
            account_id: Some(10),
            bot_id: Some(7),
            product_id: Some("BTC-USD".into()),
            status: Some("closed".into()),
            position: Position {
                id: Some(serde_json::json!(4)),
                ..Position::default()
            },
        },
        ScopedPosition {
            account_id: Some(10),
            bot_id: Some(7),
            product_id: Some("BTC-USD".into()),
            status: Some("open".into()),
            position: Position {
                id: Some(serde_json::json!(1)),
                ..Position::default()
            },
        },
        // A second account belonging to the same user must not bleed in.
        ScopedPosition {
            account_id: Some(11),
            bot_id: Some(7),
            product_id: Some("BTC-USD".into()),
            status: Some("open".into()),
            position: Position {
                id: Some(serde_json::json!(2)),
                ..Position::default()
            },
        },
        // Nor may a different user's account with the same product.
        ScopedPosition {
            account_id: Some(20),
            bot_id: Some(7),
            product_id: Some("BTC-USD".into()),
            status: Some("open".into()),
            position: Position {
                id: Some(serde_json::json!(3)),
                ..Position::default()
            },
        },
        ScopedPosition {
            account_id: Some(10),
            bot_id: Some(8),
            product_id: Some("BTC-USD".into()),
            status: Some("open".into()),
            position: Position {
                id: Some(serde_json::json!(5)),
                ..Position::default()
            },
        },
        ScopedPosition {
            account_id: Some(10),
            bot_id: Some(7),
            product_id: Some("ETH-USD".into()),
            status: Some("open".into()),
            position: Position {
                id: Some(serde_json::json!(6)),
                ..Position::default()
            },
        },
    ];
    let selected = select_scoped_position(
        &mut rows,
        PositionScope {
            account_id: Some(10),
            bot_id: Some(7),
            product_id: "BTC-USD",
        },
    )
    .unwrap();
    assert_eq!(selected.id, Some(serde_json::json!(1)));
}

#[test]
fn scoped_selection_filters_account_bot_and_product_independently_of_row_order() {
    let scope = PositionScope {
        account_id: Some(10),
        bot_id: Some(7),
        product_id: "BTC-USD",
    };
    let row =
        |account_id: Option<i64>, bot_id: Option<i64>, product_id: &str, id: i64| ScopedPosition {
            account_id,
            bot_id,
            product_id: Some(product_id.into()),
            status: Some("open".into()),
            position: Position {
                id: Some(serde_json::json!(id)),
                ..Position::default()
            },
        };

    let mut rows = vec![
        row(Some(11), Some(7), "BTC-USD", 11),
        row(Some(10), Some(7), "BTC-USD", 10),
    ];
    assert_eq!(
        select_scoped_position(&mut rows, scope).unwrap().id,
        Some(serde_json::json!(10)),
        "a foreign account listed first must not shadow the scoped row",
    );

    let mut only_foreign_account = vec![row(Some(11), Some(7), "BTC-USD", 11)];
    assert!(select_scoped_position(&mut only_foreign_account, scope).is_none());

    let mut only_foreign_bot = vec![row(Some(10), Some(8), "BTC-USD", 8)];
    assert!(select_scoped_position(&mut only_foreign_bot, scope).is_none());

    let mut only_foreign_product = vec![row(Some(10), Some(7), "ETH-USD", 7)];
    assert!(select_scoped_position(&mut only_foreign_product, scope).is_none());
}

#[test]
fn missing_account_scope_fails_closed() {
    let mut rows = vec![ScopedPosition {
        account_id: Some(10),
        bot_id: Some(7),
        product_id: Some("BTC-USD".into()),
        status: Some("open".into()),
        position: Position::default(),
    }];
    assert!(
        select_scoped_position(
            &mut rows,
            PositionScope {
                account_id: None,
                bot_id: Some(7),
                product_id: "BTC-USD"
            },
        )
        .is_none()
    );
}

#[test]
fn scoped_dispatch_uses_matching_position_for_dca() {
    let g = oracle();
    let c = case(&g, "should_buy", 39);
    let mut position = position(&g, &c).unwrap();
    position.id = Some(serde_json::json!(1));
    let mut rows = vec![ScopedPosition {
        account_id: Some(10),
        bot_id: Some(7),
        product_id: Some("BTC-USD".into()),
        status: Some("open".into()),
        position,
    }];
    let cfg = config(&g, &c);
    let mut signal = map(&c["signal_data"]);
    let inputs = c["inputs"].as_object().cloned().unwrap_or_default();
    match evaluate_scoped_intent(
        &cfg,
        &mut signal,
        &mut rows,
        PositionScope {
            account_id: Some(10),
            bot_id: Some(7),
            product_id: "BTC-USD",
        },
        c["balance"].as_f64().unwrap(),
        &inputs,
        100.0,
        1_700_000_000.0,
    )
    .unwrap()
    {
        TraderIntent::Buy { amount, reason } => {
            assert_eq!(
                amount.to_bits(),
                c["expected"][1].as_f64().unwrap().to_bits()
            );
            assert_eq!(reason, c["expected"][2].as_str().unwrap());
        }
        other => panic!("expected scoped DCA buy, got {other:?}"),
    }
}

#[test]
fn scoped_dispatch_fails_closed_for_incomplete_scope_and_ambiguous_rows() {
    let g = oracle();
    let c = case(&g, "should_buy", 39);
    let cfg = config(&g, &c);
    let inputs = c["inputs"].as_object().cloned().unwrap_or_default();
    let invalid_scopes = [
        PositionScope {
            account_id: None,
            bot_id: Some(7),
            product_id: "BTC-USD",
        },
        PositionScope {
            account_id: Some(10),
            bot_id: None,
            product_id: "BTC-USD",
        },
        PositionScope {
            account_id: Some(10),
            bot_id: Some(7),
            product_id: "",
        },
    ];
    for scope in invalid_scopes {
        let mut signal = map(&c["signal_data"]);
        let mut matching_rows = vec![ScopedPosition {
            account_id: Some(10),
            bot_id: Some(7),
            product_id: Some("BTC-USD".into()),
            status: Some("open".into()),
            position: position(&g, &c).unwrap(),
        }];
        assert_eq!(
            evaluate_scoped_intent(
                &cfg,
                &mut signal,
                &mut matching_rows,
                scope,
                c["balance"].as_f64().unwrap(),
                &inputs,
                100.0,
                1_700_000_000.0,
            )
            .unwrap(),
            TraderIntent::NoAction {
                reason: "Position scope is incomplete".into()
            },
        );
    }

    for (account_id, bot_id, status) in [
        (None, Some(7), Some("open".into())),
        (Some(10), None, Some("open".into())),
        (Some(10), Some(7), None),
    ] {
        let mut signal = map(&c["signal_data"]);
        let mut ambiguous_rows = vec![ScopedPosition {
            account_id,
            bot_id,
            product_id: Some("BTC-USD".into()),
            status,
            position: position(&g, &c).unwrap(),
        }];
        assert_eq!(
            evaluate_scoped_intent(
                &cfg,
                &mut signal,
                &mut ambiguous_rows,
                PositionScope {
                    account_id: Some(10),
                    bot_id: Some(7),
                    product_id: "BTC-USD"
                },
                c["balance"].as_f64().unwrap(),
                &inputs,
                100.0,
                1_700_000_000.0,
            )
            .unwrap(),
            TraderIntent::NoAction {
                reason: "Position scope has an ambiguous open row".into()
            },
        );
    }
}

#[test]
fn scoped_dispatch_fails_closed_when_matching_open_row_has_no_product_identity() {
    let g = oracle();
    let c = case(&g, "should_buy", 39);
    let cfg = config(&g, &c);
    let inputs = c["inputs"].as_object().cloned().unwrap_or_default();
    for product_id in [None, Some(String::new())] {
        let mut signal = map(&c["signal_data"]);
        let mut rows = vec![ScopedPosition {
            account_id: Some(10),
            bot_id: Some(7),
            product_id,
            status: Some("open".into()),
            position: position(&g, &c).unwrap(),
        }];
        assert_eq!(
            evaluate_scoped_intent(
                &cfg,
                &mut signal,
                &mut rows,
                PositionScope {
                    account_id: Some(10),
                    bot_id: Some(7),
                    product_id: "BTC-USD",
                },
                c["balance"].as_f64().unwrap(),
                &inputs,
                100.0,
                1_700_000_000.0,
            )
            .unwrap(),
            TraderIntent::NoAction {
                reason: "Position scope has an ambiguous open row".into()
            },
        );
    }
}

#[test]
fn closed_or_provably_foreign_row_without_product_identity_allows_base_entry() {
    let g = oracle();
    let c = case(&g, "should_buy", 0);
    let cfg = config(&g, &c);
    let inputs = c["inputs"].as_object().cloned().unwrap_or_default();
    for (account_id, bot_id, status) in [
        (Some(10), Some(7), "closed"),
        (Some(11), Some(7), "open"),
        (Some(10), Some(8), "open"),
    ] {
        let mut signal = map(&c["signal_data"]);
        let mut rows = vec![ScopedPosition {
            account_id,
            bot_id,
            product_id: None,
            status: Some(status.into()),
            position: Position::default(),
        }];

        assert!(matches!(
            evaluate_scoped_intent(
                &cfg,
                &mut signal,
                &mut rows,
                PositionScope {
                    account_id: Some(10),
                    bot_id: Some(7),
                    product_id: "BTC-USD",
                },
                c["balance"].as_f64().unwrap(),
                &inputs,
                100.0,
                1_700_000_000.0,
            )
            .unwrap(),
            TraderIntent::Buy { .. }
        ));
    }
}
