"""Hardware fingerprint generation for license node-locking.

First slice of Phase 2 (docs/PRPs/executable-licensing.md) -- just the
fingerprint generator. The license validator (signature verification,
background polling of a license server) and the RTS-integrated license
server (Phase 3) are not built yet; this module only produces a stable
per-machine identifier for later phases to bind a license to.
"""

import platform
import re
import subprocess
from pathlib import Path

_MACHINE_ID_PATH = Path("/etc/machine-id")
_DMI_PRODUCT_UUID_PATH = Path("/sys/class/dmi/id/product_uuid")


class HardwareFingerprintError(Exception):
    """Raised when a stable hardware identifier could not be determined."""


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
