"""Unit tests for topology-independent systemd status discovery."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
HELPER = ROOT / "deployment" / "service-status.sh"


class ServiceStatusTests(unittest.TestCase):
    def test_nginx_lookup_ignores_disabled_stale_backup(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            enabled = root / "sites-enabled"
            available = root / "sites-available"
            enabled.mkdir()
            available.mkdir()
            live_target = available / "zenithgrid"
            live_conf = enabled / "zenithgrid"
            stale_conf = available / "zenithgrid.pre-cutover-20261023"
            live_target.write_text("proxy_pass http://127.0.0.1:8100;\n")
            live_conf.symlink_to(live_target)
            stale_conf.write_text("proxy_pass http://127.0.0.1:8100;\n")
            result = subprocess.run(
                [
                    "bash",
                    "-c",
                    f'source "{HELPER}"; find_zenithgrid_nginx_conf "8100|8200" "{enabled}"',
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.stdout.strip(), str(live_conf))
            self.assertNotIn(str(stale_conf), result.stdout)

    def test_detects_nginx_static_frontend_without_backend_proxy_mode(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "zenithgrid"
            config.write_text(
                "root /var/www/zenithgrid/current;\n"
                "try_files $uri $uri/ /index.html;\n"
                "proxy_pass http://$api_upstream;\n"
            )
            result = subprocess.run(
                ["bash", "-c", f'source "{HELPER}"; nginx_config_serves_static_frontend "{config}"'],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0)

    def run_status(self, installed_units, active_units=None):
        active_units = installed_units if active_units is None else active_units
        with tempfile.TemporaryDirectory() as temp_dir:
            systemctl = Path(temp_dir) / "systemctl"
            systemctl.write_text(
                "#!/bin/sh\n"
                "scope=system\n"
                "if [ \"$1\" = \"--user\" ]; then scope=user; shift; fi\n"
                "command=$1; shift\n"
                "if [ \"$command\" = show ]; then\n"
                "  while [ $# -gt 1 ]; do shift; done\n"
                "elif [ \"$command\" = is-active ]; then\n"
                "  [ \"$1\" = --quiet ] && shift\n"
                "else exit 2; fi\n"
                "unit=$1\n"
                "key=\"$scope:$unit\"\n"
                f"case \"$key\" in {'|'.join(installed_units)})\n"
                "  [ \"$command\" = show ] && echo loaded\n"
                "  if [ \"$command\" = show ]; then exit 0; fi\n"
                "esac\n"
                f"case \"$key\" in {'|'.join(active_units)}) exit 0 ;; esac\n"
                "if [ \"$command\" = show ]; then echo not-found; exit 0; fi\n"
                "exit 3\n"
            )
            systemctl.chmod(0o755)
            env = os.environ.copy()
            env["PATH"] = f"{temp_dir}:{env['PATH']}"
            return subprocess.run(
                ["bash", "-c", f'source "{HELPER}"; show_zenithgrid_service_status'],
                check=True,
                capture_output=True,
                text=True,
                env=env,
            ).stdout

    def test_detects_lightsail_system_units(self):
        output = self.run_status(
            ["system:zenithgrid-web.service", "system:zenithgrid-trader.service", "system:zenithgrid-rs.service"]
        )
        self.assertIn("Python web: RUNNING (system unit zenithgrid-web.service)", output)
        self.assertIn("Python trader: RUNNING (system unit zenithgrid-trader.service)", output)
        self.assertIn("Rust web: RUNNING (system unit zenithgrid-rs.service)", output)
        self.assertIn("Rust market stream: NOT INSTALLED", output)

    def test_detects_fedora_user_units(self):
        output = self.run_status(
            ["user:zenithgrid-web.service", "user:zenithgrid-trader.service", "user:zenithgrid-stream-rs.service"]
        )
        self.assertIn("Python web: RUNNING (user unit zenithgrid-web.service)", output)
        self.assertIn("Python trader: RUNNING (user unit zenithgrid-trader.service)", output)
        self.assertIn("Rust market stream: RUNNING (user unit zenithgrid-stream-rs.service)", output)

    def test_detects_legacy_combined_unit_for_both_python_roles(self):
        output = self.run_status(["system:zenithgrid.service"])
        self.assertIn("Python web: RUNNING (system unit zenithgrid.service)", output)
        self.assertIn("Python trader: RUNNING (system unit zenithgrid.service)", output)

    def test_reports_no_services_without_failing(self):
        output = self.run_status([])
        self.assertIn("Python web: NOT INSTALLED", output)
        self.assertIn("Python trader: NOT INSTALLED", output)
        self.assertIn("Rust web: NOT INSTALLED", output)
        self.assertIn("Rust market stream: NOT INSTALLED", output)

    def test_reports_installed_but_inactive_units_as_stopped(self):
        output = self.run_status(
            ["system:zenithgrid-trader.service"],
            active_units=[],
        )
        self.assertIn("Python trader: STOPPED (system unit zenithgrid-trader.service)", output)


if __name__ == "__main__":
    unittest.main()
