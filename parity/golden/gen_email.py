"""Golden fixture for transactional emails, generated from the authoritative
Python email_service (SES never contacted; boto3 serializer only).

Run: backend/venv/bin/python3 parity/golden/gen_email.py  (rewrites email.json)
Rust (backend-rs/tests/golden_email.rs) must reproduce rendered subject/html/text
and the SES SendEmail form body exactly.
"""

import json
import logging
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

# Golden harness: fixed test-only JWT (silences the default-secret warning)
# and no log output — fixtures compare JSON only, so every run is stderr-quiet.
os.environ.setdefault("JWT_SECRET_KEY", "parity-golden-test-only-not-for-production")
logging.disable(logging.CRITICAL)
OUT = Path(__file__).with_name("email.json")

import boto3  # noqa: E402
from botocore import serialize  # noqa: E402

from app.services import brand_service  # noqa: E402
from app.services import email_service as es  # noqa: E402

SENDER = "noreply@example.test"

# A path that never holds a brand.json. The golden's brand is pinned to the
# committed template (branding/template/brand.json), so a machine-local
# (gitignored) branding/custom/brand.json from a white-label install cannot
# change it.
_PINNED_CUSTOM_DIR = ROOT / "branding" / ".no-custom-brand"


@contextmanager
def pinned_template_brand():
    """Render against the committed template brand, ignoring any machine custom.

    Repoints brand_service's own custom-brand directory at a path with no
    brand.json and drops its cache, so get_brand() falls through to
    branding/template/brand.json exactly as it does on a machine with no custom
    brand. Only this generator process is affected; production branding loading
    in the app is untouched (the template file itself is never modified).
    """
    with mock.patch.object(brand_service, "_CUSTOM_DIR", _PINNED_CUSTOM_DIR), \
            mock.patch.object(brand_service, "_brand_config", None):
        yield


def capture(fn, *args, **kwargs):
    sent = {}

    def fake_send(to, subject, html, text):
        sent.update(to=to, subject=subject, html=html, text=text)
        return True

    with mock.patch.object(es, "_send_email", fake_send), \
            mock.patch.object(es, "_email_enabled", lambda: True):
        fn(*args, **kwargs)
    return sent


def ses_form(to, subject, html, text):
    """Real boto3 query serialization of what _send_email passes to send_email."""
    client = boto3.client("ses", region_name="us-east-1",
                          aws_access_key_id="AKIDEXAMPLE", aws_secret_access_key="x")
    op = client.meta.service_model.operation_model("SendEmail")
    params = dict(
        Source=SENDER,
        Destination={"ToAddresses": [to]},
        Message={
            "Subject": {"Data": subject, "Charset": "UTF-8"},
            "Body": {"Html": {"Data": html, "Charset": "UTF-8"},
                     "Text": {"Data": text, "Charset": "UTF-8"}},
        },
    )
    req = serialize.create_serializer("query").serialize_to_request(params, op)
    return {k: v for k, v in req["body"].items()}


def main():
    with pinned_template_brand():
        cases = []
        _build_cases(cases)
        brand = es._brand()
        OUT.write_text(json.dumps({"brand": brand, "sender": SENDER, "cases": cases},
                                  indent=1, sort_keys=True) + "\n")
    print(f"wrote {len(cases)} cases")


def _build_cases(cases):
    for to, url, name, code in [
        ("a@example.test", "https://app.test/verify-email?token=abc", "Alice", "123456"),
        ("b@example.test", "https://app.test/verify-email?token=def", "", ""),
        ("c@example.test", "https://app.test/v?a=1&b=2", "Bob <b>&", "000042"),
        ("x@example.test", "https://app.test/v?t=\"x'", '"><img src=x onerror=alert(1)>', "1<2"),
        ("y@example.test", "javascript:alert(1)", "Eve", "9"),
    ]:
        cases.append(dict(kind="verification", args=dict(to=to, url=url, name=name, code=code),
                          out=capture(es.send_verification_email, to, url, name, code)))
    for to, url, name in [("d@example.test", "https://app.test/reset-password?token=t", "Dee"),
                          ("e@example.test", "https://app.test/reset-password?token=u", ""),
                          ("e2@example.test", "HTTPS://app.test/r?a=1&b=2", "<script>x</script>")]:
        cases.append(dict(kind="reset", args=dict(to=to, url=url, name=name),
                          out=capture(es.send_password_reset_email, to, url, name)))
    for to, code, url, name in [("f@example.test", "654321", "https://app.test/mfa-email-verify?token=m", "Fay"),
                                ("g@example.test", "000001", "https://app.test/mfa-email-verify?token=n", ""),
                                ("g2@example.test", "<1>", "data:text/html,x", "\"><b>")]:
        cases.append(dict(kind="mfa", args=dict(to=to, code=code, url=url, name=name),
                          out=capture(es.send_mfa_verification_email, to, code, url, name)))
    for role, inviter, acct in [("manager", "Hank", "Main Coinbase"), ("observer", "Ivy & Co", "Paper \"1\""),
                                ("manager", '"><img src=x onerror=alert(1)>', "<b>Acct</b>'s")]:
        to, url = "h@example.test", "https://app.test/accept-invite?token=i"
        cases.append(dict(kind="invitation", args=dict(to=to, url=url, inviter=inviter, role=role, account=acct),
                          out=capture(es.send_invitation_email, to, url, inviter, role, acct)))
    for c in cases:
        o = c["out"]
        c["ses_form"] = ses_form(o["to"], o["subject"], o["html"], o["text"])


if __name__ == "__main__":
    main()
