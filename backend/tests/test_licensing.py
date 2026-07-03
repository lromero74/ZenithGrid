"""Tests for backend/app/licensing.py -- hardware fingerprint generation.

First slice of Phase 2 (docs/PRPs/executable-licensing.md) -- just the
fingerprint generator, not the full license validator or the RTS-integrated
license server (Phase 3), which don't exist yet. Cross-platform system
calls are mocked; only the macOS path is exercised against the real OS
call in test_gui_setup.py-style "real" integration, since dev/CI run on
macOS.
"""

from unittest.mock import patch

import pytest

from app.licensing import (
    HardwareFingerprintError,
    _linux_machine_id,
    _macos_hardware_uuid,
    _windows_hardware_uuid,
    get_hardware_fingerprint,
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
