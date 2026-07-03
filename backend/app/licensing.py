"""Hardware fingerprinting and license activation/verification.

Phase 2 (fingerprinting) + first slice of Phase 3 (activation against RTS
as the integrated license server -- docs/PRPs/executable-licensing.md).
Not built yet: the background enforcement loop (periodic re-verify, 7-day
offline grace period, safety shutdown of trading loops) -- that's a later
slice, once this activation/verification core is proven out.
"""

import json
import platform
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import httpx
from jose import JWTError, jwt

from app.utils.resource_paths import get_backend_root

_MACHINE_ID_PATH = Path("/etc/machine-id")
_DMI_PRODUCT_UUID_PATH = Path("/sys/class/dmi/id/product_uuid")

# TODO(Phase 3): placeholder -- replace with the real ES256 public key once
# RTS generates its production signing keypair. Every token verifies
# against THIS constant, so activate_license()/verify_license_locally()
# cannot work correctly in production until it's updated. Mirrors the
# DEFAULT_JWT_SECRET pattern in app/config.py (a hardcoded module constant
# for a security-relevant value, not user-configurable via .env).
ZENITHGRID_LICENSE_PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
PLACEHOLDER-NOT-YET-GENERATED
-----END PUBLIC KEY-----"""

DEFAULT_RTS_LICENSE_API_URL = "https://romerotechsolutions.com/api/public/zenithgrid"
DEFAULT_LICENSE_CACHE_PATH = get_backend_root() / "license_cache.json"


class HardwareFingerprintError(Exception):
    """Raised when a stable hardware identifier could not be determined."""


class LicenseActivationError(Exception):
    """Raised when RTS rejects an activation attempt (bad key, expired,
    revoked, suspended) or the request itself fails (network error)."""


class LicenseNotActivatedError(Exception):
    """Raised by verify_license_locally() when no license has been
    activated on this machine yet (no cache file)."""


class LicenseInvalidError(Exception):
    """Raised when a cached license token fails local verification --
    bad/tampered signature, expired, or bound to a different machine's
    hardware fingerprint."""


def _macos_hardware_uuid() -> str | None:
    try:
        result = subprocess.run(
            ["system_profiler", "SPHardwareDataType"],
            capture_output=True, text=True, timeout=10,
        )
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    match = re.search(r"Hardware UUID:\s*(\S+)", result.stdout)
    return match.group(1) if match else None


def _linux_machine_id() -> str | None:
    for path in (_MACHINE_ID_PATH, _DMI_PRODUCT_UUID_PATH):
        try:
            value = path.read_text().strip()
        except OSError:
            continue
        if value:
            return value
    return None


def _windows_hardware_uuid() -> str | None:
    try:
        result = subprocess.run(
            ["wmic", "csproduct", "get", "uuid"],
            capture_output=True, text=True, timeout=10,
        )
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    match = re.search(r"([0-9A-Fa-f-]{36})", result.stdout)
    return match.group(1) if match else None


_PLATFORM_FINGERPRINT_FUNC_NAMES = {
    "Darwin": "_macos_hardware_uuid",
    "Linux": "_linux_machine_id",
    "Windows": "_windows_hardware_uuid",
}


def get_hardware_fingerprint() -> str:
    """A stable identifier for the machine this process is running on.

    Raises HardwareFingerprintError rather than returning an empty/placeholder
    value -- a license bound to a missing fingerprint would silently accept
    any machine, defeating node-locking.
    """
    system = platform.system()
    func_name = _PLATFORM_FINGERPRINT_FUNC_NAMES.get(system)
    if func_name is None:
        raise HardwareFingerprintError(f"Unsupported platform for hardware fingerprinting: {system}")

    # Looked up by name (not a pre-bound dict of function objects) so tests
    # can patch e.g. app.licensing._macos_hardware_uuid directly.
    fingerprint = globals()[func_name]()
    if not fingerprint:
        raise HardwareFingerprintError(f"Hardware fingerprint could not be determined on {system}")
    return fingerprint


def _post_to_rts(path: str, payload: dict, base_url: str) -> dict:
    """POSTs to an RTS public ZenithGrid licensing endpoint, returning the
    parsed JSON body. Raises LicenseActivationError on a network failure or
    a non-JSON response body (an HTML error/maintenance page, a
    misconfigured endpoint) -- RTS-reported errors are returned as a
    normal dict for the caller to inspect, only transport/parse failures
    raise here."""
    try:
        response = httpx.post(f"{base_url}{path}", json=payload, timeout=10)
    except httpx.HTTPError as e:
        raise LicenseActivationError(f"Could not reach the license server: {e}") from e
    try:
        return response.json()
    except ValueError as e:
        raise LicenseActivationError(f"License server returned an invalid response: {e}") from e


def _verify_token(token: str) -> dict:
    """Verifies a license token's ES256 signature against the embedded
    public key and checks its expiry. Raises LicenseInvalidError rather
    than propagating python-jose's JWTError -- callers shouldn't need to
    know which JWT library is in use."""
    try:
        return jwt.decode(token, ZENITHGRID_LICENSE_PUBLIC_KEY, algorithms=["ES256"])
    except JWTError as e:
        message = str(e)
        if "expired" in message.lower():
            raise LicenseInvalidError(f"License token has expired: {e}") from e
        raise LicenseInvalidError(f"License token failed verification: {e}") from e


def activate_license(
    license_key: str, base_url: str = DEFAULT_RTS_LICENSE_API_URL,
    cache_path: Path = DEFAULT_LICENSE_CACHE_PATH,
) -> dict:
    """Activates a license against RTS, binding this machine's hardware
    fingerprint (deactivating any previously-active device for this
    license). Persists the returned token to a local cache file on
    success. Raises LicenseActivationError (RTS rejected the key, or the
    request failed) or LicenseInvalidError (RTS returned a token that
    doesn't verify -- checked before persisting, as defense in depth
    against a compromised or misconfigured server response)."""
    fingerprint = get_hardware_fingerprint()
    response = _post_to_rts(
        "/activate",
        {"license_key": license_key, "hardware_fingerprint": fingerprint},
        base_url,
    )
    if not response.get("success"):
        raise LicenseActivationError(
            f"{response.get('code', 'ACTIVATION_FAILED')}: {response.get('message', 'Activation failed')}"
        )

    token = response["data"]["token"]
    _verify_token(token)  # raises LicenseInvalidError before we persist anything

    cached = {
        "token": token,
        "license_id": response["data"].get("license_id"),
        "plan_name": response["data"]["plan_name"],
        "expires_at": response["data"]["expires_at"],
        "activated_at": datetime.now(timezone.utc).isoformat(),
    }
    cache_path.write_text(json.dumps(cached, indent=2))
    return cached


def verify_license_locally(cache_path: Path = DEFAULT_LICENSE_CACHE_PATH) -> dict:
    """Verifies the cached license token without contacting RTS: checks
    the ES256 signature, expiry, and that the token's hardware_fingerprint
    claim matches this machine's current fingerprint. Raises
    LicenseNotActivatedError if no license has been activated on this
    machine, or LicenseInvalidError if the cached token doesn't verify."""
    if not cache_path.exists():
        raise LicenseNotActivatedError(
            "No license has been activated on this machine -- run `zenithgrid --activate-license=<key>`."
        )

    cached = json.loads(cache_path.read_text())
    payload = _verify_token(cached["token"])

    current_fingerprint = get_hardware_fingerprint()
    if payload.get("hardware_fingerprint") != current_fingerprint:
        raise LicenseInvalidError(
            "License token's hardware fingerprint does not match this machine -- "
            "re-activate with `zenithgrid --activate-license=<key>`."
        )

    return payload
