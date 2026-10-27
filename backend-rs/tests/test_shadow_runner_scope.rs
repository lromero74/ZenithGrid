//! Scope and environment guards for the read-only shadow decision runner
//! (T-rust-shadow-decision-runner). Pure decision functions only — the thin
//! environment reader (`require_development`) is covered by subprocess tests
//! of the real binary, never by mutating this process's environment here.

use zenith::shadow_runner::{PAPER_ACCOUNTS, require_development_from, validate_account_scope};

#[test]
fn paper_allowlist_is_exactly_accounts_7_8_9() {
    assert_eq!(PAPER_ACCOUNTS, [7, 8, 9]);
}

#[test]
fn allowlisted_accounts_pass_scope() {
    for account in PAPER_ACCOUNTS {
        assert!(
            validate_account_scope(account).is_ok(),
            "account {account} must be in scope"
        );
    }
}

#[test]
fn real_money_account_1_is_refused() {
    assert!(validate_account_scope(1).is_err());
}

#[test]
fn outside_allowlist_is_refused() {
    for account in [0, 2, 6, 10, 42, -7] {
        assert!(
            validate_account_scope(account).is_err(),
            "account {account} must be refused"
        );
    }
}

#[test]
fn production_environment_is_refused() {
    assert!(require_development_from(Some("production")).is_err());
    assert!(require_development_from(Some("Production")).is_err());
    assert!(require_development_from(Some("PRODUCTION")).is_err());
}

#[test]
fn development_allowlist_is_exactly_dev_variants() {
    for env in [
        "development",
        "dev",
        "test",
        "Development",
        "DEV",
        "TEST",
        " dev ",
    ] {
        assert!(
            require_development_from(Some(env)).is_ok(),
            "{env:?} must be an accepted development value"
        );
    }
}

#[test]
fn missing_or_empty_environment_is_refused() {
    assert!(require_development_from(None).is_err());
    assert!(require_development_from(Some("")).is_err());
    assert!(require_development_from(Some("   ")).is_err());
}

#[test]
fn non_development_environments_are_refused() {
    for env in [
        "production",
        "Production",
        "PRODUCTION",
        " production ",
        "staging",
        "prod",
        "developmentX",
    ] {
        assert!(
            require_development_from(Some(env)).is_err(),
            "{env:?} must be refused"
        );
    }
}
