"""Tests for backend/app/licensing.py -- hardware fingerprinting and
license activation/verification.

First slice of Phase 2 (fingerprinting) and Phase 3 (activation against
RTS as the integrated license server) of
docs/PRPs/executable-licensing.md. The background enforcement loop (7-day
offline grace period, safety shutdown) is a later slice, not here.
Cross-platform system calls are mocked; only the macOS path is exercised
against the real OS call in test_gui_setup.py-style "real" integration,
since dev/CI run on macOS.
"""

import json
import time
from unittest.mock import patch

import pytest
from jose import jwt as jose_jwt

from app.licensing import (
    HardwareFingerprintError,
    LicenseActivationError,
    LicenseInvalidError,
    LicenseNotActivatedError,
    _linux_machine_id,
    _macos_hardware_uuid,
    _windows_hardware_uuid,
    activate_license,
    get_hardware_fingerprint,
    verify_license_locally,
)


class TestMacosHardwareUuid:
    def test_parses_hardware_uuid_from_system_profiler_output(self):
        output = (
            "Hardware:\n\n"
            "    Hardware Overview:\n\n"
            "      Model Name: MacBook Pro\n"
            "      Hardware UUID: 12345678-ABCD-1234-ABCD-1234567890AB\n"
        )
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            mock_run.return_value.stdout = output
            assert _macos_hardware_uuid() == "12345678-ABCD-1234-ABCD-1234567890AB"

    def test_returns_none_when_uuid_line_missing(self):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            mock_run.return_value.stdout = "Hardware:\n\n    Hardware Overview:\n\n      Model Name: MacBook Pro\n"
            assert _macos_hardware_uuid() is None

    def test_returns_none_when_command_fails(self):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 1
            mock_run.return_value.stdout = ""
            assert _macos_hardware_uuid() is None

    def test_returns_none_when_command_not_found(self):
        with patch("subprocess.run", side_effect=FileNotFoundError()):
            assert _macos_hardware_uuid() is None


class TestLinuxMachineId:
    def test_reads_etc_machine_id(self, tmp_path):
        machine_id_path = tmp_path / "machine-id"
        machine_id_path.write_text("abc123def456\n")
        with patch("app.licensing._MACHINE_ID_PATH", machine_id_path), \
                patch("app.licensing._DMI_PRODUCT_UUID_PATH", tmp_path / "does-not-exist"):
            assert _linux_machine_id() == "abc123def456"

    def test_falls_back_to_dmi_product_uuid_when_machine_id_missing(self, tmp_path):
        dmi_path = tmp_path / "product_uuid"
        dmi_path.write_text("12345678-ABCD-1234-ABCD-1234567890AB\n")
        with patch("app.licensing._MACHINE_ID_PATH", tmp_path / "does-not-exist"), \
                patch("app.licensing._DMI_PRODUCT_UUID_PATH", dmi_path):
            assert _linux_machine_id() == "12345678-ABCD-1234-ABCD-1234567890AB"

    def test_returns_none_when_neither_source_exists(self, tmp_path):
        with patch("app.licensing._MACHINE_ID_PATH", tmp_path / "no-machine-id"), \
                patch("app.licensing._DMI_PRODUCT_UUID_PATH", tmp_path / "no-dmi-uuid"):
            assert _linux_machine_id() is None

    def test_returns_none_on_permission_error(self, tmp_path):
        machine_id_path = tmp_path / "machine-id"
        machine_id_path.write_text("abc123\n")
        with patch("app.licensing._MACHINE_ID_PATH", machine_id_path), \
                patch("pathlib.Path.read_text", side_effect=PermissionError()):
            assert _linux_machine_id() is None


class TestWindowsHardwareUuid:
    def test_parses_uuid_from_wmic_output(self):
        output = "UUID\n12345678-ABCD-1234-ABCD-1234567890AB\n"
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            mock_run.return_value.stdout = output
            assert _windows_hardware_uuid() == "12345678-ABCD-1234-ABCD-1234567890AB"

    def test_returns_none_when_command_fails(self):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 1
            mock_run.return_value.stdout = ""
            assert _windows_hardware_uuid() is None

    def test_returns_none_when_command_not_found(self):
        with patch("subprocess.run", side_effect=FileNotFoundError()):
            assert _windows_hardware_uuid() is None


class TestGetHardwareFingerprint:
    def test_dispatches_to_macos_on_darwin(self):
        with patch("app.licensing.platform.system", return_value="Darwin"), \
                patch("app.licensing._macos_hardware_uuid", return_value="mac-uuid-123"):
            assert get_hardware_fingerprint() == "mac-uuid-123"

    def test_dispatches_to_linux_on_linux(self):
        with patch("app.licensing.platform.system", return_value="Linux"), \
                patch("app.licensing._linux_machine_id", return_value="linux-id-456"):
            assert get_hardware_fingerprint() == "linux-id-456"

    def test_dispatches_to_windows_on_windows(self):
        with patch("app.licensing.platform.system", return_value="Windows"), \
                patch("app.licensing._windows_hardware_uuid", return_value="win-uuid-789"):
            assert get_hardware_fingerprint() == "win-uuid-789"

    def test_raises_on_unsupported_platform(self):
        with patch("app.licensing.platform.system", return_value="Plan9"):
            with pytest.raises(HardwareFingerprintError, match="Plan9"):
                get_hardware_fingerprint()

    def test_raises_when_platform_lookup_returns_none(self):
        """Fail fast rather than silently returning an empty/placeholder
        fingerprint that could bind a license to the wrong (empty)
        identity."""
        with patch("app.licensing.platform.system", return_value="Darwin"), \
                patch("app.licensing._macos_hardware_uuid", return_value=None):
            with pytest.raises(HardwareFingerprintError, match="could not be determined"):
                get_hardware_fingerprint()

    def test_fingerprint_is_stable_across_calls(self):
        """Same machine must always produce the same fingerprint -- callers
        rely on this for hardware-locking a license."""
        with patch("app.licensing.platform.system", return_value="Darwin"), \
                patch("app.licensing._macos_hardware_uuid", return_value="stable-uuid"):
            assert get_hardware_fingerprint() == get_hardware_fingerprint()


# A throwaway ES256 test keypair -- NOT the real production key (that's
# generated fresh on the RTS side and never appears in source). Used to
# construct real, cryptographically valid test tokens so verification is
# exercised against a genuine signature, not just mocked.
_TEST_PRIVATE_KEY = """-----BEGIN PRIVATE KEY-----
MIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQgt7E7WEGoQPK7wWoz
tmDE9rmikS4s68A63H6DZ5y2EbqhRANCAATWVY1rudT0jzvHCDp56XXTnhkpRewO
Zpi9AU6jzTwtUkiHAr6vD1TJAj1dMTMHsZfHLH2qjTHZFStNAz3Tc/tw
-----END PRIVATE KEY-----"""

_TEST_PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE1lWNa7nU9I87xwg6eel1054ZKUXs
DmaYvQFOo808LVJIhwK+rw9UyQI9XTEzB7GXxyx9qo0x2RUrTQM903P7cA==
-----END PUBLIC KEY-----"""


def _make_test_token(**overrides):
    payload = {
        "license_id": "license-123",
        "plan_name": "standard",
        "expires_at": None,
        "hardware_fingerprint": "stable-uuid",
        "issued_at": "2026-07-03T00:00:00Z",
    }
    payload.update(overrides)
    return jose_jwt.encode(payload, _TEST_PRIVATE_KEY, algorithm="ES256")


class TestPostToRts:
    def test_raises_activation_error_on_non_json_response(self):
        """REGRESSION: a reachable server that returns a non-JSON body
        (an HTML error/maintenance page, a misconfigured endpoint) must
        not crash with an unhandled JSONDecodeError -- found by actually
        running --activate-license against a real (if unreachable-as-
        expected) network call."""
        from app.licensing import LicenseActivationError, _post_to_rts

        class FakeResponse:
            def json(self):
                raise ValueError("Expecting value: line 1 column 1 (char 0)")

        with patch("httpx.post", return_value=FakeResponse()):
            with pytest.raises(LicenseActivationError):
                _post_to_rts("/activate", {}, "https://example.com")


class TestProductionPublicKey:
    def test_embedded_public_key_is_valid_es256_key(self):
        """The hardcoded ZENITHGRID_LICENSE_PUBLIC_KEY (RTS's real signing
        key) must be a well-formed EC public key -- a copy-paste typo would
        otherwise silently break every real activation with an opaque
        error at runtime instead of failing loudly here."""
        from cryptography.hazmat.primitives.serialization import load_pem_public_key
        from cryptography.hazmat.primitives.asymmetric import ec

        from app.licensing import ZENITHGRID_LICENSE_PUBLIC_KEY

        assert "PLACEHOLDER" not in ZENITHGRID_LICENSE_PUBLIC_KEY
        key = load_pem_public_key(ZENITHGRID_LICENSE_PUBLIC_KEY.encode())
        assert isinstance(key, ec.EllipticCurvePublicKey)
        assert isinstance(key.curve, ec.SECP256R1)  # ES256 uses P-256


class TestActivateLicense:
    def test_happy_path_persists_cache_file(self, tmp_path):
        cache_path = tmp_path / "license_cache.json"
        token = _make_test_token()
        fake_response = {
            "success": True,
            "data": {"token": token, "plan_name": "standard", "expires_at": None},
        }
        with patch("app.licensing.get_hardware_fingerprint", return_value="stable-uuid"), \
                patch("app.licensing._post_to_rts", return_value=fake_response), \
                patch("app.licensing.ZENITHGRID_LICENSE_PUBLIC_KEY", _TEST_PUBLIC_KEY):
            result = activate_license("ZG-TEST-KEY", cache_path=cache_path)

        assert result["plan_name"] == "standard"
        assert cache_path.exists()
        cached = json.loads(cache_path.read_text())
        assert cached["token"] == token
        assert cached["plan_name"] == "standard"
        assert "activated_at" in cached

    def test_rejects_a_token_that_does_not_verify_before_persisting(self, tmp_path):
        """Defense in depth -- never persist a token whose signature we
        can't verify, even if RTS claims success."""
        cache_path = tmp_path / "license_cache.json"
        bad_token = jose_jwt.encode(
            {"license_id": "x", "plan_name": "standard", "expires_at": None, "hardware_fingerprint": "stable-uuid"},
            "not-the-real-key-just-a-string-long-enough-for-hs256",
            algorithm="HS256",
        )
        fake_response = {"success": True, "data": {"token": bad_token, "plan_name": "standard", "expires_at": None}}
        with patch("app.licensing.get_hardware_fingerprint", return_value="stable-uuid"), \
                patch("app.licensing._post_to_rts", return_value=fake_response), \
                patch("app.licensing.ZENITHGRID_LICENSE_PUBLIC_KEY", _TEST_PUBLIC_KEY):
            with pytest.raises(LicenseInvalidError):
                activate_license("ZG-TEST-KEY", cache_path=cache_path)
        assert not cache_path.exists()

    def test_raises_on_rts_error_response(self, tmp_path):
        cache_path = tmp_path / "license_cache.json"
        fake_response = {"success": False, "message": "License key not found", "code": "LICENSE_NOT_FOUND"}
        with patch("app.licensing.get_hardware_fingerprint", return_value="stable-uuid"), \
                patch("app.licensing._post_to_rts", return_value=fake_response):
            with pytest.raises(LicenseActivationError, match="LICENSE_NOT_FOUND"):
                activate_license("ZG-BOGUS", cache_path=cache_path)
        assert not cache_path.exists()


class TestVerifyLicenseLocally:
    def test_raises_when_no_cache_file_exists(self, tmp_path):
        cache_path = tmp_path / "does-not-exist.json"
        with pytest.raises(LicenseNotActivatedError):
            verify_license_locally(cache_path=cache_path)

    def test_happy_path_returns_payload(self, tmp_path):
        cache_path = tmp_path / "license_cache.json"
        token = _make_test_token()
        cache_path.write_text(json.dumps({
            "token": token, "license_id": "license-123", "plan_name": "standard",
            "expires_at": None, "activated_at": "2026-07-03T00:00:00Z",
        }))
        with patch("app.licensing.get_hardware_fingerprint", return_value="stable-uuid"), \
                patch("app.licensing.ZENITHGRID_LICENSE_PUBLIC_KEY", _TEST_PUBLIC_KEY):
            result = verify_license_locally(cache_path=cache_path)
        assert result["license_id"] == "license-123"
        assert result["plan_name"] == "standard"

    def test_raises_on_expired_token(self, tmp_path):
        cache_path = tmp_path / "license_cache.json"
        token = jose_jwt.encode(
            {
                "license_id": "license-123", "plan_name": "standard", "expires_at": None,
                "hardware_fingerprint": "stable-uuid", "iat": int(time.time()) - 100000,
                "exp": int(time.time()) - 50000,
            },
            _TEST_PRIVATE_KEY, algorithm="ES256",
        )
        cache_path.write_text(json.dumps({"token": token}))
        with patch("app.licensing.get_hardware_fingerprint", return_value="stable-uuid"), \
                patch("app.licensing.ZENITHGRID_LICENSE_PUBLIC_KEY", _TEST_PUBLIC_KEY):
            with pytest.raises(LicenseInvalidError, match="expired"):
                verify_license_locally(cache_path=cache_path)

    def test_raises_when_fingerprint_does_not_match_current_machine(self, tmp_path):
        """The cached token was issued for a different machine (e.g. the
        cache file was copied over) -- must not be trusted here."""
        cache_path = tmp_path / "license_cache.json"
        token = _make_test_token(hardware_fingerprint="a-different-machine")
        cache_path.write_text(json.dumps({"token": token}))
        with patch("app.licensing.get_hardware_fingerprint", return_value="stable-uuid"), \
                patch("app.licensing.ZENITHGRID_LICENSE_PUBLIC_KEY", _TEST_PUBLIC_KEY):
            with pytest.raises(LicenseInvalidError, match="fingerprint"):
                verify_license_locally(cache_path=cache_path)

    def test_raises_on_tampered_token(self, tmp_path):
        cache_path = tmp_path / "license_cache.json"
        token = _make_test_token()
        tampered = token[:-2] + "xx"
        cache_path.write_text(json.dumps({"token": tampered}))
        with patch("app.licensing.get_hardware_fingerprint", return_value="stable-uuid"), \
                patch("app.licensing.ZENITHGRID_LICENSE_PUBLIC_KEY", _TEST_PUBLIC_KEY):
            with pytest.raises(LicenseInvalidError):
                verify_license_locally(cache_path=cache_path)
