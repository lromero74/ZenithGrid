//! Port of app/services/email_service.py (SES transport + the four
//! transactional templates the Rust-served auth/sharing routes send).
//!
//! Python is authoritative: rendered subject/HTML/text are golden-compared
//! against it (parity/golden/gen_email.py -> email.json). Transport is SES v1
//! `SendEmail` (Query API) with a hand-written SigV4 signer, behind the
//! injected [`SesHttp`] seam so tests never touch the network.
//!
//! Credentials come ONLY from the settings (.env) — never an instance role or
//! default chain (past prod bug: boto3 fell back to a role in the wrong
//! account). Missing keys => the send fails closed (logged, returns false).
//!
//! Not ported: `EMAIL_PROVIDER=smtp` (home installs) — logged and skipped.
//! Like Python, templates interpolate names/URLs unescaped (kept for parity).

use std::future::Future;
use std::pin::Pin;

use chrono::{DateTime, Utc};
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::config::Settings;
use crate::exchange::hmac_sha256;

pub type BoxFut<'a, T> = Pin<Box<dyn Future<Output = T> + Send + 'a>>;

/// Sends one HTML+text email; returns whether it was sent (Python `_send_email`).
pub trait Mailer: Send + Sync {
    fn send<'a>(
        &'a self,
        to: &'a str,
        subject: &'a str,
        html: &'a str,
        text: &'a str,
    ) -> BoxFut<'a, bool>;
}

/// Raw HTTPS POST seam for SES (url, headers, body) -> (status, body).
pub trait SesHttp: Send + Sync {
    fn post<'a>(
        &'a self,
        url: &'a str,
        headers: Vec<(String, String)>,
        body: String,
    ) -> BoxFut<'a, Result<(u16, String), String>>;
}

pub struct ReqwestSesHttp(reqwest::Client);

impl ReqwestSesHttp {
    pub fn new() -> Self {
        Self(reqwest::Client::new())
    }
}

impl Default for ReqwestSesHttp {
    fn default() -> Self {
        Self::new()
    }
}

impl SesHttp for ReqwestSesHttp {
    fn post<'a>(
        &'a self,
        url: &'a str,
        headers: Vec<(String, String)>,
        body: String,
    ) -> BoxFut<'a, Result<(u16, String), String>> {
        Box::pin(async move {
            let mut req = self.0.post(url).timeout(std::time::Duration::from_secs(20));
            for (k, v) in headers {
                req = req.header(k, v);
            }
            let resp = req.body(body).send().await.map_err(|e| e.to_string())?;
            let status = resp.status().as_u16();
            let text = resp.text().await.map_err(|e| e.to_string())?;
            Ok((status, text))
        })
    }
}

// ---------------------------------------------------------------------------
// Email settings (mirrors _email_provider/_email_enabled/_sender_email)
// ---------------------------------------------------------------------------

#[derive(Clone, Default)]
pub struct EmailConfig {
    pub provider: String,
    pub ses_enabled: bool,
    pub sender: String,
    pub region: String,
    pub access_key: String,
    pub secret_key: String,
    /// Test override (`SES_ENDPOINT_URL`), e.g. `http://127.0.0.1:1234`.
    pub endpoint: String,
}

impl std::fmt::Debug for EmailConfig {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EmailConfig")
            .field("provider", &self.provider)
            .field("ses_enabled", &self.ses_enabled)
            .field("sender", &self.sender)
            .field("region", &self.region)
            .field("access_key", &"<redacted>")
            .field("secret_key", &"<redacted>")
            .field("endpoint", &self.endpoint)
            .finish()
    }
}

impl EmailConfig {
    pub fn from_settings(s: &Settings) -> Self {
        let sender = if s.email_from_email.is_empty() {
            s.ses_sender_email.clone()
        } else {
            s.email_from_email.clone()
        };
        Self {
            provider: s.email_provider.clone(),
            ses_enabled: s.ses_enabled,
            sender,
            region: s.ses_region.clone(),
            access_key: s.aws_access_key_id.clone(),
            secret_key: s.aws_secret_access_key.clone(),
            endpoint: s.ses_endpoint_url.trim_end_matches('/').to_string(),
        }
    }

    /// Normalized provider ("disabled" -> "none"; empty -> ses/none by flag).
    pub fn provider(&self) -> String {
        let p = self.provider.trim().to_lowercase();
        if !p.is_empty() {
            return if p == "disabled" { "none".into() } else { p };
        }
        if self.ses_enabled {
            "ses".into()
        } else {
            "none".into()
        }
    }

    pub fn enabled(&self) -> bool {
        let p = self.provider();
        if p == "none" {
            return false;
        }
        !(p == "ses" && !self.ses_enabled)
    }
}

// ---------------------------------------------------------------------------
// SigV4
// ---------------------------------------------------------------------------

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn sha256_hex(data: &[u8]) -> String {
    hex(&Sha256::digest(data))
}

/// RFC 3986 percent-encoding (unreserved kept) — AWS canonical form.
pub fn uri_encode(s: &str) -> String {
    let mut out = String::new();
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(b as char)
            }
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

pub struct SigV4<'a> {
    pub access_key: &'a str,
    pub secret_key: &'a str,
    pub region: &'a str,
    pub service: &'a str,
}

impl SigV4<'_> {
    /// Returns (Authorization header value, signed-headers list) for a request
    /// with already-final `headers` (lower-case names, sorted by the caller).
    pub fn authorization(
        &self,
        method: &str,
        path: &str,
        query: &str,
        headers: &[(String, String)],
        body: &[u8],
        now: DateTime<Utc>,
    ) -> String {
        let amz_date = now.format("%Y%m%dT%H%M%SZ").to_string();
        let date = &amz_date[..8];
        let canonical_headers: String = headers
            .iter()
            .map(|(k, v)| format!("{}:{}\n", k, v.trim()))
            .collect();
        let signed = headers
            .iter()
            .map(|(k, _)| k.as_str())
            .collect::<Vec<_>>()
            .join(";");
        let canonical = format!(
            "{method}\n{path}\n{query}\n{canonical_headers}\n{signed}\n{}",
            sha256_hex(body)
        );
        let scope = format!("{date}/{}/{}/aws4_request", self.region, self.service);
        let to_sign = format!(
            "AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{}",
            sha256_hex(canonical.as_bytes())
        );
        let k = hmac_sha256(
            format!("AWS4{}", self.secret_key).as_bytes(),
            date.as_bytes(),
        );
        let k = hmac_sha256(&k, self.region.as_bytes());
        let k = hmac_sha256(&k, self.service.as_bytes());
        let k = hmac_sha256(&k, b"aws4_request");
        let sig = hex(&hmac_sha256(&k, to_sign.as_bytes()));
        format!(
            "AWS4-HMAC-SHA256 Credential={}/{scope}, SignedHeaders={signed}, Signature={sig}",
            self.access_key
        )
    }
}

// ---------------------------------------------------------------------------
// SES mailer
// ---------------------------------------------------------------------------

/// Form body of SES v1 `SendEmail` (same fields Python's `send_email` sends).
pub fn ses_send_email_body(
    source: &str,
    to: &str,
    subject: &str,
    html: &str,
    text: &str,
) -> String {
    let pairs: [(&str, &str); 10] = [
        ("Action", "SendEmail"),
        ("Destination.ToAddresses.member.1", to),
        ("Message.Body.Html.Charset", "UTF-8"),
        ("Message.Body.Html.Data", html),
        ("Message.Body.Text.Charset", "UTF-8"),
        ("Message.Body.Text.Data", text),
        ("Message.Subject.Charset", "UTF-8"),
        ("Message.Subject.Data", subject),
        ("Source", source),
        ("Version", "2010-12-01"),
    ];
    pairs
        .iter()
        .map(|(k, v)| format!("{}={}", uri_encode(k), uri_encode(v)))
        .collect::<Vec<_>>()
        .join("&")
}

pub struct SesMailer<H: SesHttp> {
    pub config: EmailConfig,
    pub http: H,
    pub clock: fn() -> DateTime<Utc>,
}

impl<H: SesHttp> SesMailer<H> {
    pub fn new(config: EmailConfig, http: H) -> Self {
        Self {
            config,
            http,
            clock: Utc::now,
        }
    }

    async fn send_inner(&self, to: &str, subject: &str, html: &str, text: &str) -> bool {
        let c = &self.config;
        if !c.enabled() {
            tracing::warn!("Email disabled, skipping email to {to}");
            return false;
        }
        if c.provider() != "ses" {
            tracing::error!(
                "EMAIL_PROVIDER={} not supported by the Rust backend; email to {to} not sent",
                c.provider()
            );
            return false;
        }
        if c.access_key.is_empty() || c.secret_key.is_empty() {
            tracing::error!(
                "AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY unset; email to {to} not sent"
            );
            return false;
        }
        let (url, host) = if c.endpoint.is_empty() {
            let host = format!("email.{}.amazonaws.com", c.region);
            (format!("https://{host}/"), host)
        } else {
            let authority = c
                .endpoint
                .split_once("://")
                .map_or(c.endpoint.as_str(), |x| x.1);
            (format!("{}/", c.endpoint), authority.to_string())
        };
        let body = ses_send_email_body(&c.sender, to, subject, html, text);
        let now = (self.clock)();
        let headers = vec![
            (
                "content-type".to_string(),
                "application/x-www-form-urlencoded; charset=utf-8".to_string(),
            ),
            ("host".to_string(), host.clone()),
            (
                "x-amz-date".to_string(),
                now.format("%Y%m%dT%H%M%SZ").to_string(),
            ),
        ];
        let auth = SigV4 {
            access_key: &c.access_key,
            secret_key: &c.secret_key,
            region: &c.region,
            service: "ses",
        }
        .authorization("POST", "/", "", &headers, body.as_bytes(), now);
        let mut send_headers = headers;
        send_headers.push(("authorization".to_string(), auth));
        match self.http.post(&url, send_headers, body).await {
            Ok((200, _)) => {
                tracing::info!("Email sent to {to}");
                true
            }
            Ok((status, text)) => {
                tracing::error!(
                    "SES error sending to {to}: HTTP {status} {}",
                    text.chars().take(300).collect::<String>()
                );
                false
            }
            Err(e) => {
                tracing::error!("Failed to send email to {to}: {e}");
                false
            }
        }
    }
}

impl<H: SesHttp> Mailer for SesMailer<H> {
    fn send<'a>(
        &'a self,
        to: &'a str,
        subject: &'a str,
        html: &'a str,
        text: &'a str,
    ) -> BoxFut<'a, bool> {
        Box::pin(self.send_inner(to, subject, html, text))
    }
}

/// Mailer that drops everything (tests / unconfigured).
pub struct NullMailer;

impl Mailer for NullMailer {
    fn send<'a>(&'a self, _: &'a str, _: &'a str, _: &'a str, _: &'a str) -> BoxFut<'a, bool> {
        Box::pin(async { false })
    }
}

// ---------------------------------------------------------------------------
// Templates (mirror email_service.py string-for-string)
// ---------------------------------------------------------------------------

pub struct Rendered {
    pub subject: String,
    pub html: String,
    pub text: String,
}

fn b(brand: &Value, key: &str) -> String {
    brand
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string()
}

fn header(brand: &Value) -> String {
    format!(
        "<div style=\"text-align: center; padding: 20px 0; border-bottom: 1px solid #334155;\">\
         <h1 style=\"color: #3b82f6; margin: 0; font-size: 24px;\">{}</h1>\
         <p style=\"color: #94a3b8; margin: 5px 0 0 0; font-size: 14px;\">{}</p></div>",
        b(brand, "shortName"),
        b(brand, "tagline")
    )
}

fn footer(brand: &Value) -> String {
    format!(
        "<div style=\"border-top: 1px solid #334155; padding: 15px 0; text-align: center;\">\
         <p style=\"color: #64748b; font-size: 12px; margin: 0;\">&copy; {}</p></div>",
        b(brand, "copyright")
    )
}

const WRAP_OPEN: &str = "<div style=\"font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; background-color: #0f172a; color: #e2e8f0;\">";

/// HTML-escape a user-controlled value exactly like Python's
/// `html.escape(s, quote=True)`: & < > " ' -> &amp; &lt; &gt; &quot; &#x27;.
pub fn esc(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&#x27;"),
            _ => out.push(c),
        }
    }
    out
}

/// Escape a URL for HTML; anything that is not http(s) collapses to "#"
/// (mirrors Python `_esc_url`).
pub fn esc_url(url: &str) -> String {
    let l = url.to_lowercase();
    if l.starts_with("http://") || l.starts_with("https://") {
        esc(url)
    } else {
        "#".to_string()
    }
}

/// Strip CR/LF from a subject (header-injection guard; Python `_clean_subject`).
pub fn clean_subject(subject: &str) -> String {
    subject.replace(['\r', '\n'], "")
}

fn button(url: &str, label: &str) -> String {
    format!(
        "<div style=\"text-align: center; padding: 25px 0;\"><a href=\"{url}\" style=\"display: inline-block; background-color: #3b82f6; color: #ffffff; text-decoration: none; padding: 14px 32px; border-radius: 8px; font-weight: 600; font-size: 16px;\">{label}</a></div>",
        url = esc_url(url)
    )
}

fn code_box(label: &str, code: &str) -> String {
    format!(
        "<div style=\"text-align: center; padding: 20px 0; margin: 15px 0; background-color: #1e293b; border-radius: 8px; border: 1px solid #334155;\"><p style=\"color: #94a3b8; font-size: 13px; margin: 0 0 8px 0;\">{label}</p><p style=\"color: #f1f5f9; font-size: 32px; font-weight: 700; letter-spacing: 8px; margin: 0; font-family: monospace;\">{code}</p></div>",
        code = esc(code)
    )
}

fn copy_link(url: &str) -> String {
    format!(
        "<p style=\"color: #64748b; font-size: 12px; margin-top: 20px; word-break: break-all;\">Or copy this link: {url}</p>",
        url = esc_url(url)
    )
}

pub fn verification_email(
    brand: &Value,
    verification_url: &str,
    display_name: &str,
    to: &str,
    code: &str,
) -> Rendered {
    let short = b(brand, "shortName");
    let name = if display_name.is_empty() {
        to
    } else {
        display_name
    };
    let (code_section, code_text) = if code.is_empty() {
        (String::new(), String::new())
    } else {
        (
            code_box("Or enter this verification code:", code),
            format!("\nOr enter this verification code: {code}\n"),
        )
    };
    let name_h = esc(name);
    let html = format!(
        "{WRAP_OPEN}{}<div style=\"padding: 30px 0;\"><h2 style=\"color: #f1f5f9; margin: 0 0 15px 0;\">Welcome, {name_h}!</h2><p style=\"color: #cbd5e1; line-height: 1.6;\">Thanks for creating an account. Please verify your email address to get started.</p>{}{code_section}<p style=\"color: #94a3b8; font-size: 13px; line-height: 1.5;\">This link and code expire in 24 hours. If you didn't create this account, you can safely ignore this email.</p>{}</div>{}</div>",
        header(brand),
        button(verification_url, "Verify Email Address"),
        copy_link(verification_url),
        footer(brand)
    );
    let text = format!(
        "Welcome to {short}, {name}!\n\nPlease verify your email by visiting:\n{verification_url}\n{code_text}\nThis link and code expire in 24 hours.\nIf you didn't create this account, ignore this email."
    );
    Rendered {
        subject: format!("Verify your email - {short}"),
        html,
        text,
    }
}

pub fn password_reset_email(
    brand: &Value,
    reset_url: &str,
    display_name: &str,
    to: &str,
) -> Rendered {
    let short = b(brand, "shortName");
    let name = if display_name.is_empty() {
        to
    } else {
        display_name
    };
    let name_h = esc(name);
    let html = format!(
        "{WRAP_OPEN}{}<div style=\"padding: 30px 0;\"><h2 style=\"color: #f1f5f9; margin: 0 0 15px 0;\">Password Reset</h2><p style=\"color: #cbd5e1; line-height: 1.6;\">Hi {name_h}, we received a request to reset your password. Click the button below to choose a new one.</p>{}<p style=\"color: #94a3b8; font-size: 13px; line-height: 1.5;\">This link expires in 1 hour. If you didn't request a password reset, you can safely ignore this email.</p>{}</div>{}</div>",
        header(brand),
        button(reset_url, "Reset Password"),
        copy_link(reset_url),
        footer(brand)
    );
    let text = format!(
        "Hi {name},\n\nWe received a request to reset your password.\nVisit this link to set a new password:\n{reset_url}\n\nThis link expires in 1 hour.\nIf you didn't request this, ignore this email."
    );
    Rendered {
        subject: format!("Reset your password - {short}"),
        html,
        text,
    }
}

pub fn mfa_verification_email(
    brand: &Value,
    code: &str,
    link_url: &str,
    display_name: &str,
    to: &str,
) -> Rendered {
    let short = b(brand, "shortName");
    let name = if display_name.is_empty() {
        to
    } else {
        display_name
    };
    let (name_h, link_h) = (esc(name), esc_url(link_url));
    let html = format!(
        "{WRAP_OPEN}{}<div style=\"padding: 30px 0;\"><h2 style=\"color: #f1f5f9; margin: 0 0 15px 0;\">Login Verification</h2><p style=\"color: #cbd5e1; line-height: 1.6;\">Hi {name_h}, a login attempt was made on your account. Use the code below or click the button to verify your identity.</p>{}<div style=\"text-align: center; padding: 20px 0;\"><a href=\"{link_h}\" style=\"display: inline-block; background-color: #3b82f6; color: #ffffff; text-decoration: none; padding: 14px 32px; border-radius: 8px; font-weight: 600; font-size: 16px;\">Verify Login</a></div><p style=\"color: #94a3b8; font-size: 13px; line-height: 1.5;\">This code and link expire in 5 minutes. If you didn't attempt to log in, please change your password immediately.</p>{}</div>{}</div>",
        header(brand),
        code_box("Your verification code:", code),
        copy_link(link_url),
        footer(brand)
    );
    let text = format!(
        "Hi {name},\n\nA login attempt was made on your {short} account.\n\nYour verification code: {code}\n\nOr click this link to verify: {link_url}\n\nThis code and link expire in 5 minutes.\nIf you didn't attempt to log in, please change your password immediately."
    );
    Rendered {
        subject: format!("Login verification code - {short}"),
        html,
        text,
    }
}

pub fn invitation_email(
    brand: &Value,
    accept_url: &str,
    inviter_name: &str,
    role: &str,
    account_name: &str,
) -> Rendered {
    let short = b(brand, "shortName");
    let manager = role == "manager";
    let role_label = if manager { "Manager" } else { "Observer" };
    let role_description = if manager {
        "manage bots, view positions, and run reports"
    } else {
        "view account activity in read-only mode"
    };
    let (inviter_h, account_h, accept_h) =
        (esc(inviter_name), esc(account_name), esc_url(accept_url));
    let html = format!(
        "{WRAP_OPEN}{}<div style=\"padding: 30px 0;\"><h2 style=\"color: #f1f5f9; margin: 0 0 15px 0;\">You've been invited as {role_label}</h2><p style=\"color: #cbd5e1; line-height: 1.6;\"><strong style=\"color: #f1f5f9;\">{inviter_h}</strong> has invited you to {role_description} on their account <strong style=\"color: #f1f5f9;\">{account_h}</strong>.</p><div style=\"background-color: #1e293b; border-radius: 8px; border: 1px solid #334155; padding: 16px; margin: 20px 0;\"><p style=\"color: #94a3b8; margin: 0 0 4px 0; font-size: 12px;\">ROLE</p><p style=\"color: #3b82f6; margin: 0; font-size: 18px; font-weight: 600;\">{role_label}</p></div><div style=\"text-align: center; padding: 25px 0;\"><a href=\"{accept_h}\" style=\"display: inline-block; background-color: #3b82f6; color: #ffffff; text-decoration: none; padding: 14px 32px; border-radius: 8px; font-weight: 600; font-size: 16px;\">View Invitation &rarr;</a></div><p style=\"color: #94a3b8; font-size: 13px; line-height: 1.5;\">You must be logged in as the account that received this invitation to accept it. This link expires in 7 days and can only be used once. If you were not expecting this invitation, you can safely ignore this email.</p></div>{}</div>",
        header(brand),
        footer(brand)
    );
    let text = format!(
        "{inviter_name} has invited you to {role_description} on {account_name} ({short}) as {role_label}.\n\nView invitation: {accept_url}\n\nYou must log in as the invited email address to accept. This link expires in 7 days and can only be used once."
    );
    Rendered {
        subject: format!("{inviter_name} invited you to co-manage {account_name} on {short}"),
        html,
        text,
    }
}

// ---------------------------------------------------------------------------
// Route-facing senders (Python's call sites build the URL from FRONTEND_URL).
// All are non-fatal: the bool result is ignored by callers, like Python's
// try/except around each send.
// ---------------------------------------------------------------------------

async fn deliver(mailer: &dyn Mailer, to: &str, r: Rendered) -> bool {
    mailer
        .send(to, &clean_subject(&r.subject), &r.html, &r.text)
        .await
}

pub async fn send_verification(
    mailer: &dyn Mailer,
    brand: &Value,
    frontend_url: &str,
    to: &str,
    display_name: Option<&str>,
    token: &str,
    code: &str,
) -> bool {
    let url = format!("{frontend_url}/verify-email?token={token}");
    let r = verification_email(brand, &url, display_name.unwrap_or(""), to, code);
    deliver(mailer, to, r).await
}

pub async fn send_password_reset(
    mailer: &dyn Mailer,
    brand: &Value,
    frontend_url: &str,
    to: &str,
    display_name: Option<&str>,
    token: &str,
) -> bool {
    let url = format!("{frontend_url}/reset-password?token={token}");
    deliver(
        mailer,
        to,
        password_reset_email(brand, &url, display_name.unwrap_or(""), to),
    )
    .await
}

pub async fn send_mfa_verification(
    mailer: &dyn Mailer,
    brand: &Value,
    frontend_url: &str,
    to: &str,
    display_name: Option<&str>,
    token: &str,
    code: &str,
) -> bool {
    let url = format!("{frontend_url}/mfa-email-verify?token={token}");
    deliver(
        mailer,
        to,
        mfa_verification_email(brand, code, &url, display_name.unwrap_or(""), to),
    )
    .await
}

pub struct Invite<'a> {
    pub to: &'a str,
    pub token: &'a str,
    pub inviter_name: &'a str,
    pub role: &'a str,
    pub account_name: &'a str,
}

pub async fn send_invitation(
    mailer: &dyn Mailer,
    brand: &Value,
    frontend_url: &str,
    inv: &Invite<'_>,
) -> bool {
    let url = format!("{frontend_url}/accept-invite?token={}", inv.token);
    let r = invitation_email(brand, &url, inv.inviter_name, inv.role, inv.account_name);
    deliver(mailer, inv.to, r).await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn email_config_debug_redacts_secrets() {
        let config = EmailConfig {
            provider: "ses".to_string(),
            ses_enabled: true,
            sender: "test@example.com".to_string(),
            region: "us-east-1".to_string(),
            access_key: "AKIA1234567890ABCDEF".to_string(),
            secret_key: "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY".to_string(),
            endpoint: String::new(),
        };

        let debug_str = format!("{:?}", config);

        // Secret key must not appear in debug output
        assert!(
            !debug_str.contains("wJalrXUtnFEMI"),
            "Secret access key should not appear in Debug output"
        );
        assert!(
            !debug_str.contains("wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"),
            "Secret key should not appear in Debug output"
        );

        // Redacted marker must be present
        assert!(
            debug_str.contains("<redacted>"),
            "Debug output should contain '<redacted>' for secret fields"
        );

        // Non-secret fields should be visible
        assert!(debug_str.contains("ses"), "provider should be visible");
        assert!(
            debug_str.contains("test@example.com"),
            "sender should be visible"
        );
        assert!(debug_str.contains("us-east-1"), "region should be visible");
    }

    fn brand() -> Value {
        serde_json::json!({"shortName": "T", "tagline": "t", "copyright": "c"})
    }

    const XSS: &str = "\"><img src=x onerror=alert(1)>";

    #[test]
    fn esc_matches_python_html_escape() {
        assert_eq!(esc("&<>\"'"), "&amp;&lt;&gt;&quot;&#x27;");
    }

    #[test]
    fn invitation_escapes_html_but_not_text() {
        let r = invitation_email(&brand(), "https://x/i?a=1&b=\"", XSS, "manager", "<b>A</b>");
        assert!(!r.html.contains(XSS) && !r.html.contains("<b>A</b>"));
        assert!(r.html.contains("&lt;b&gt;A&lt;/b&gt;") && r.html.contains("a=1&amp;b=&quot;"));
        assert!(r.text.contains(XSS) && r.text.contains("<b>A</b>"));
    }

    #[test]
    fn verification_reset_mfa_escape_name_code_and_block_js_url() {
        let v = verification_email(&brand(), "https://x/v", XSS, "a@b.c", "1<2");
        assert!(!v.html.contains(XSS) && v.html.contains("1&lt;2"));
        let r = password_reset_email(&brand(), "https://x/r", XSS, "a@b.c");
        assert!(!r.html.contains(XSS) && r.text.contains(XSS));
        let m = mfa_verification_email(&brand(), "1", "javascript:alert(1)", XSS, "a@b.c");
        assert!(!m.html.contains("javascript:") && m.html.contains("href=\"#\""));
        assert!(!m.html.contains(XSS));
    }

    #[test]
    fn clean_subject_strips_crlf() {
        assert_eq!(clean_subject("a\r\nBcc: x"), "aBcc: x");
    }
}
