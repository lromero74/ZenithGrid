use serde_json::Value;
use zenith::entry_gate::{EntryGateInput, evaluate_entry_volume_gate};

fn fixture() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/golden/entry_gates.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn random_fixture() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/golden/entry_gates_random.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

#[test]
fn entry_gate_matches_python_golden_vectors() {
    let golden = fixture();
    let cases = golden["cases"].as_array().unwrap();
    for case in cases {
        let input: EntryGateInput = serde_json::from_value(case["input"].clone()).unwrap();
        let got = serde_json::to_value(evaluate_entry_volume_gate(&input)).unwrap();
        assert_eq!(got, case["expected"], "case {}", case["input"]["name"]);
    }
}

#[test]
fn named_real_account_safeguard_vectors_are_present() {
    let cases = fixture()["cases"].as_array().unwrap().clone();
    for name in [
        "real_account_blocked_without_threshold",
        "paper_account_unrestricted_counterpart",
        "real_account_allow_unrestricted_counterpart",
    ] {
        assert!(cases.iter().any(|case| case["input"]["name"] == name));
    }
}

#[test]
fn entry_gate_matches_seeded_python_random_golden() {
    let golden = random_fixture();
    let mut mismatches = Vec::new();
    for case in golden["cases"].as_array().unwrap() {
        assert!(
            case.get("oracle_exception").is_none(),
            "oracle exception in {}",
            case["input"]["name"]
        );
        let input: EntryGateInput = serde_json::from_value(case["input"].clone()).unwrap();
        let got = serde_json::to_value(evaluate_entry_volume_gate(&input)).unwrap();
        if got != case["expected"] {
            mismatches.push(format!(
                "{}: got {got}, expected {}",
                case["input"]["name"], case["expected"]
            ));
        }
    }
    assert!(
        mismatches.is_empty(),
        "{} random golden mismatches: {}",
        mismatches.len(),
        mismatches
            .iter()
            .take(10)
            .cloned()
            .collect::<Vec<_>>()
            .join("\n")
    );
}
