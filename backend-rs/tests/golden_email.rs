//! Golden parity: Rust email templates + SES form body vs the authoritative
//! Python email_service (parity/golden/gen_email.py). Also SigV4 and the
//! mailer's request shape, with a fake transport (never touches AWS).

use std::collections::BTreeMap;
use std::sync::Mutex;

use chrono::{TimeZone, Utc};
use serde_json::Value;
use zenith::email::*;

fn fixture() -> Value {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../parity/golden/email.json");
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn s(v: &Value, k: &str) -> String {
    v[k].as_str().unwrap().to_string()
}

fn render(kind: &str, brand: &Value, a: &Value) -> Rendered {
    match kind {
        "verification" => verification_email(
            brand,
            &s(a, "url"),
            &s(a, "name"),
            &s(a, "to"),
            &s(a, "code"),
        ),
        "reset" => password_reset_email(brand, &s(a, "url"), &s(a, "name"), &s(a, "to")),
        "mfa" => mfa_verification_email(
            brand,
            &s(a, "code"),
            &s(a, "url"),
            &s(a, "name"),
            &s(a, "to"),
        ),
        "invitation" => invitation_email(
            brand,
            &s(a, "url"),
            &s(a, "inviter"),
            &s(a, "role"),
            &s(a, "account"),
        ),
        k => panic!("{k}"),
    }
}

fn decode_form(body: &str) -> BTreeMap<String, String> {
    body.split('&')
        .map(|kv| {
            let (k, v) = kv.split_once('=').unwrap();
            (pct_decode(k), pct_decode(v))
        })
        .collect()
}

fn pct_decode(s: &str) -> String {
    let b = s.as_bytes();
    let mut out = Vec::new();
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%' {
            out.push(u8::from_str_radix(&s[i + 1..i + 3], 16).unwrap());
            i += 3;
        } else {
            out.push(b[i]);
            i += 1;
        }
    }
    String::from_utf8(out).unwrap()
}

#[test]
fn templates_and_ses_form_match_python() {
    let f = fixture();
    let brand = &f["brand"];
    let sender = s(&f, "sender");
    let cases = f["cases"].as_array().unwrap();
    assert!(cases.len() >= 9);
    for c in cases {
        let kind = c["kind"].as_str().unwrap();
        let r = render(kind, brand, &c["args"]);
        let o = &c["out"];
        assert_eq!(r.subject, s(o, "subject"), "{kind} subject");
        assert_eq!(r.html, s(o, "html"), "{kind} html {}", c["args"]);
        assert_eq!(r.text, s(o, "text"), "{kind} text");
        let body = ses_send_email_body(&sender, &s(o, "to"), &r.subject, &r.html, &r.text);
        let got = decode_form(&body);
        let want: BTreeMap<String, String> = c["ses_form"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_string()))
            .collect();
        assert_eq!(got, want, "{kind} ses form");
    }
}

#[test]
fn sigv4_matches_aws_documented_vector() {
    // AWS docs "Signature Version 4 signing process" GET example (iam ListUsers).
    let sig = SigV4 {
        access_key: "AKIDEXAMPLE",
        secret_key: "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
        region: "us-east-1",
        service: "iam",
    };
    let headers = vec![
        (
            "content-type".to_string(),
            "application/x-www-form-urlencoded; charset=utf-8".to_string(),
        ),
        ("host".to_string(), "iam.amazonaws.com".to_string()),
        ("x-amz-date".to_string(), "20150830T123600Z".to_string()),
    ];
    let now = Utc.with_ymd_and_hms(2015, 8, 30, 12, 36, 0).unwrap();
    let auth = sig.authorization(
        "GET",
        "/",
        "Action=ListUsers&Version=2010-05-08",
        &headers,
        b"",
        now,
    );
    assert_eq!(
        auth,
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/iam/aws4_request, \
         SignedHeaders=content-type;host;x-amz-date, \
         Signature=5d672d79c15b13162d9279b0855cfba6789a8edb4c82c400e06b5924a6f2b5d7"
    );
}

type Call = (String, Vec<(String, String)>, String);

#[derive(Default)]
struct FakeHttp {
    calls: Mutex<Vec<Call>>,
    status: u16,
    fail: bool,
}

impl SesHttp for FakeHttp {
    fn post<'a>(
        &'a self,
        url: &'a str,
        headers: Vec<(String, String)>,
        body: String,
    ) -> BoxFut<'a, Result<(u16, String), String>> {
        self.calls
            .lock()
            .unwrap()
            .push((url.to_string(), headers, body));
        let r = if self.fail {
            Err("boom".to_string())
        } else {
            Ok((self.status, "<x/>".to_string()))
        };
        Box::pin(async move { r })
    }
}

fn cfg() -> EmailConfig {
    EmailConfig {
        provider: "ses".into(),
        ses_enabled: true,
        sender: "noreply@example.test".into(),
        region: "us-east-1".into(),
        access_key: "AKIDEXAMPLE".into(),
        secret_key: "secret".into(),
        endpoint: String::new(),
    }
}

fn fixed() -> chrono::DateTime<Utc> {
    Utc.with_ymd_and_hms(2026, 10, 12, 1, 2, 3).unwrap()
}

#[tokio::test]
async fn mailer_posts_signed_ses_request() {
    let m = SesMailer {
        config: cfg(),
        http: FakeHttp {
            status: 200,
            ..Default::default()
        },
        clock: fixed,
    };
    assert!(m.send("a@example.test", "Subj", "<b>h</b>", "t").await);
    let calls = m.http.calls.lock().unwrap();
    let (url, headers, body) = &calls[0];
    assert_eq!(url, "https://email.us-east-1.amazonaws.com/");
    let h: BTreeMap<_, _> = headers.iter().cloned().collect();
    assert_eq!(h["x-amz-date"], "20261012T010203Z");
    assert!(h["authorization"].starts_with(
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20261012/us-east-1/ses/aws4_request, SignedHeaders=content-type;host;x-amz-date, Signature="
    ));
    let form = decode_form(body);
    assert_eq!(form["Destination.ToAddresses.member.1"], "a@example.test");
    assert_eq!(form["Source"], "noreply@example.test");
    assert_eq!(form["Message.Subject.Data"], "Subj");
}

#[tokio::test]
async fn mailer_failures_return_false() {
    let m = SesMailer {
        config: cfg(),
        http: FakeHttp {
            status: 400,
            ..Default::default()
        },
        clock: fixed,
    };
    assert!(!m.send("a@x.test", "s", "h", "t").await);
    let m = SesMailer {
        config: cfg(),
        http: FakeHttp {
            fail: true,
            ..Default::default()
        },
        clock: fixed,
    };
    assert!(!m.send("a@x.test", "s", "h", "t").await);
}

#[tokio::test]
async fn mailer_without_explicit_keys_fails_closed_and_never_calls_network() {
    let mut c = cfg();
    c.access_key.clear();
    let m = SesMailer {
        config: c,
        http: FakeHttp {
            status: 200,
            ..Default::default()
        },
        clock: fixed,
    };
    assert!(!m.send("a@x.test", "s", "h", "t").await);
    assert!(m.http.calls.lock().unwrap().is_empty());
}

#[tokio::test]
async fn mailer_disabled_or_smtp_sends_nothing() {
    for (provider, enabled) in [
        ("none", true),
        ("disabled", true),
        ("ses", false),
        ("smtp", true),
    ] {
        let mut c = cfg();
        c.provider = provider.into();
        c.ses_enabled = enabled;
        let m = SesMailer {
            config: c,
            http: FakeHttp {
                status: 200,
                ..Default::default()
            },
            clock: fixed,
        };
        assert!(!m.send("a@x.test", "s", "h", "t").await, "{provider}");
        assert!(m.http.calls.lock().unwrap().is_empty());
    }
}

#[tokio::test]
async fn mailer_endpoint_override_signs_for_that_host() {
    let mut c = cfg();
    c.endpoint = "http://127.0.0.1:9999".into();
    let m = SesMailer {
        config: c,
        http: FakeHttp {
            status: 200,
            ..Default::default()
        },
        clock: fixed,
    };
    assert!(m.send("a@x.test", "s", "h", "t").await);
    let calls = m.http.calls.lock().unwrap();
    assert_eq!(calls[0].0, "http://127.0.0.1:9999/");
    let h: BTreeMap<_, _> = calls[0].1.iter().cloned().collect();
    assert_eq!(h["host"], "127.0.0.1:9999");
}
