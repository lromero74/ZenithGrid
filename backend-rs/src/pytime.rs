//! Python-compatible datetime rendering. The Python backend stores naive UTC
//! datetimes and FastAPI serializes them with `datetime.isoformat()`, which
//! omits the fractional part when microseconds are zero.

use chrono::{Local, NaiveDate, NaiveDateTime, Timelike, Utc};

/// `datetime.isoformat()` for a naive datetime.
pub fn isoformat(dt: &NaiveDateTime) -> String {
    let micros = dt.nanosecond() / 1_000;
    if micros == 0 {
        dt.format("%Y-%m-%dT%H:%M:%S").to_string()
    } else {
        format!("{}.{:06}", dt.format("%Y-%m-%dT%H:%M:%S"), micros)
    }
}

/// `datetime.isoformat()` for an aware UTC datetime (`...+00:00`).
pub fn isoformat_utc(dt: &chrono::DateTime<Utc>) -> String {
    format!("{}+00:00", isoformat(&dt.naive_utc()))
}

/// `app.utils.timeutil.utcnow()`: naive UTC, microsecond precision.
pub fn utcnow() -> NaiveDateTime {
    let now = Utc::now().naive_utc();
    now.with_nanosecond(now.nanosecond() / 1_000 * 1_000)
        .unwrap_or(now)
}

/// `datetime.date.today()`: the server-local calendar date. Python savings
/// math (`expense_service`) uses `date.today()`, which is local — not UTC.
/// The two disagree whenever UTC and local are on different dates, so any
/// Rust mirror of a `date.today()` call site must use this, never
/// `utcnow().date()`. Both backends run on the same host in every
/// environment (dev, parity, prod), so local agrees everywhere it matters.
pub fn local_today() -> NaiveDate {
    Local::now().date_naive()
}

/// Optional naive datetime as JSON (`null` or `isoformat()`).
pub fn opt_iso(dt: &Option<NaiveDateTime>) -> serde_json::Value {
    match dt {
        Some(d) => serde_json::Value::String(isoformat(d)),
        None => serde_json::Value::Null,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::NaiveDate;

    #[test]
    fn aware_isoformat_matches_python() {
        let d = NaiveDate::from_ymd_opt(2026, 9, 27).unwrap();
        assert_eq!(
            isoformat_utc(&d.and_hms_opt(12, 0, 30).unwrap().and_utc()),
            "2026-09-27T12:00:30+00:00"
        );
        assert_eq!(
            isoformat_utc(&d.and_hms_micro_opt(12, 0, 30, 7).unwrap().and_utc()),
            "2026-09-27T12:00:30.000007+00:00"
        );
    }

    #[test]
    fn isoformat_matches_python() {
        let d = NaiveDate::from_ymd_opt(2026, 9, 25).unwrap();
        assert_eq!(
            isoformat(&d.and_hms_micro_opt(5, 42, 48, 210_584).unwrap()),
            "2026-09-25T05:42:48.210584"
        );
        assert_eq!(
            isoformat(&d.and_hms_micro_opt(5, 42, 48, 5).unwrap()),
            "2026-09-25T05:42:48.000005"
        );
        assert_eq!(
            isoformat(&d.and_hms_opt(5, 42, 48).unwrap()),
            "2026-09-25T05:42:48"
        );
    }
}
