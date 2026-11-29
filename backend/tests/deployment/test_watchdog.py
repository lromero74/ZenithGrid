"""Isolated watchdog tests. All external commands are stubbed; no real services."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[3] / "deployment" / "zenithgrid-watchdog.sh"
STUB = r'''#!/usr/bin/env python3
import os, pathlib, sys
root = pathlib.Path(os.environ['STUB_DIR'])
command = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
with (root / 'calls').open('a') as f:
    f.write(command + ' ' + ' '.join(args) + '\n')
if command == 'systemctl':
    if 'is-enabled' in args and 'zenithgrid.target' in args:
        sys.exit(0 if os.environ.get('SPLIT') == '1' else 1)
    if '--property=ActiveState' in args:
        print(os.environ.get('MANAGER_STATE', 'active'))
    elif '--property=ActiveEnterTimestamp' in args:
        print('mock-started')
    elif 'restart' in args:
        (root / 'restarted').touch()
elif command == 'date':
    print(1000 if '-d' in args else 1000 + int(os.environ.get('MANAGER_AGE', '600')))
elif command == 'sleep':
    tick = root / 'ticks'
    tick.write_text(str(int(tick.read_text() if tick.exists() else '0') + int(args[0])))
elif command == 'curl':
    ticks = int((root / 'ticks').read_text()) if (root / 'ticks').exists() else 0
    recovery = int(os.environ.get('RECOVERY_AFTER', '9999'))
    port = next(a for a in args if a.startswith('http')).split(':')[2].split('/')[0]
    healthy_ports = os.environ.get('HEALTHY_PORTS', '').split(',')
    up = os.environ.get('INITIAL_HEALTHY') == '1' or port in healthy_ports or ticks >= recovery
    print('200' if up else '000', end='')
else:
    sys.exit('Forbidden external command: ' + command)
'''


class WatchdogTests(unittest.TestCase):
    def run_in(self, folder, **overrides):
        """One watchdog run in FOLDER (stubs installed once; state file persists across runs)."""
        root = Path(folder)
        for command in ['systemctl', 'curl', 'date', 'sleep', 'podman', 'distrobox']:
            path = root / command
            if not path.exists():
                path.write_text(STUB)
                path.chmod(0o755)
        if (root / 'calls').exists():
            (root / 'calls').unlink()
        # Restart-path tests keep their single-check meaning unless they set K explicitly.
        overrides.setdefault('ZENITHGRID_WATCHDOG_CONSECUTIVE', '1')
        env = {
            **os.environ, 'STUB_DIR': folder, 'PATH': folder + os.pathsep + os.environ['PATH'],
            'ZENITHGRID_WATCHDOG_STATE_DIR': folder, **overrides,
        }
        result = subprocess.run(['bash', str(SCRIPT)], env=env, text=True, capture_output=True, timeout=20)
        calls = (root / 'calls').read_text() if (root / 'calls').exists() else ''
        self.assertNotIn('podman ', calls)
        self.assertNotIn('distrobox ', calls)
        self.assertNotIn('stream.service', calls)
        return result, calls

    def run_watchdog(self, **overrides):
        with tempfile.TemporaryDirectory() as folder:
            return self.run_in(folder, **overrides)

    def test_healthy_no_restart(self):
        result, calls = self.run_watchdog(INITIAL_HEALTHY='1')
        self.assertEqual(result.returncode, 0)
        self.assertNotIn('restart', calls)

    def test_external_restart_gets_grace_for_leader_expiry(self):
        result, calls = self.run_watchdog(MANAGER_AGE='25')
        self.assertEqual(result.returncode, 0)
        self.assertNotIn('restart', calls)

    def test_failed_health_recovers_after_lease_ttl_and_retry(self):
        result, calls = self.run_watchdog(RECOVERY_AFTER='45')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls.count('restart zenithgrid-local.service'), 1)
        self.assertEqual(calls.count('sleep 5'), 9)

    def test_permanent_failure_does_not_recycle_container(self):
        result, calls = self.run_watchdog(ZENITHGRID_WATCHDOG_STARTUP_GRACE_SECONDS='10')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls.count('restart zenithgrid-local.service'), 1)

    def test_intentional_stop_is_preserved(self):
        result, calls = self.run_watchdog(MANAGER_STATE='inactive')
        self.assertEqual(result.returncode, 0)
        self.assertNotIn('restart', calls)

    def test_activating_manager_is_preserved(self):
        result, calls = self.run_watchdog(MANAGER_STATE='activating')
        self.assertEqual(result.returncode, 0)
        self.assertNotIn('restart', calls)

    def test_failed_manager_gets_one_recovery_attempt(self):
        result, calls = self.run_watchdog(MANAGER_STATE='failed', RECOVERY_AFTER='5')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls.count('restart zenithgrid-local.service'), 1)

    def test_split_units_recover_only_the_unhealthy_role(self):
        """Per-service units (zenithgrid.target): a dead trader restarts the
        trader unit only; web, Postgres and Valkey keep running."""
        result, calls = self.run_watchdog(SPLIT='1', HEALTHY_PORTS='8100', RECOVERY_AFTER='15')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls.count('restart zenithgrid-trader.service'), 1)
        self.assertNotIn('restart zenithgrid-web.service', calls)
        self.assertNotIn('zenithgrid-local.service', calls)

    def test_split_units_healthy_no_restart(self):
        result, calls = self.run_watchdog(SPLIT='1', INITIAL_HEALTHY='1')
        self.assertEqual(result.returncode, 0)
        self.assertNotIn('restart', calls)

    def test_split_unit_in_startup_grace_is_left_alone(self):
        result, calls = self.run_watchdog(SPLIT='1', HEALTHY_PORTS='8101', MANAGER_AGE='25')
        self.assertEqual(result.returncode, 0)
        self.assertNotIn('restart', calls)

    def test_split_units_permanent_failure_reports_without_recycling(self):
        result, calls = self.run_watchdog(
            SPLIT='1', HEALTHY_PORTS='8101', ZENITHGRID_WATCHDOG_STARTUP_GRACE_SECONDS='10',
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls.count('restart zenithgrid-web.service'), 1)

    def test_invalid_grace_is_rejected_before_external_commands(self):
        for grace in ['0', '-1', '01', '3601', '999999999999999999999999', 'garbage', 'a[$(touch unwanted)]']:
            with self.subTest(grace=grace):
                result, calls = self.run_watchdog(ZENITHGRID_WATCHDOG_STARTUP_GRACE_SECONDS=grace)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(calls, '')


class ConsecutiveUnhealthyTests(unittest.TestCase):
    """ZENITHGRID_WATCHDOG_CONSECUTIVE: restart only after K consecutive unhealthy observations."""

    run_in = WatchdogTests.run_in
    run_watchdog = WatchdogTests.run_watchdog

    def test_one_unhealthy_check_does_not_restart_by_default(self):
        with tempfile.TemporaryDirectory() as folder:
            result, calls = self.run_in(folder, ZENITHGRID_WATCHDOG_CONSECUTIVE='3', RECOVERY_AFTER='1')
            self.assertEqual(result.returncode, 0)
            self.assertNotIn('restart', calls)
            self.assertIn('unhealthy 1/3, not restarting yet', result.stdout)

    def test_two_consecutive_failures_do_not_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            self.run_in(folder, ZENITHGRID_WATCHDOG_CONSECUTIVE='3', RECOVERY_AFTER='1')
            result, calls = self.run_in(folder, ZENITHGRID_WATCHDOG_CONSECUTIVE='3', RECOVERY_AFTER='1')
            self.assertEqual(result.returncode, 0)
            self.assertNotIn('restart', calls)
            self.assertIn('unhealthy 2/3, not restarting yet', result.stdout)

    def test_third_consecutive_failure_restarts_once(self):
        with tempfile.TemporaryDirectory() as folder:
            self.run_in(folder, ZENITHGRID_WATCHDOG_CONSECUTIVE='3', RECOVERY_AFTER='1')
            self.run_in(folder, ZENITHGRID_WATCHDOG_CONSECUTIVE='3', RECOVERY_AFTER='1')
            result, calls = self.run_in(folder, ZENITHGRID_WATCHDOG_CONSECUTIVE='3', RECOVERY_AFTER='1')
            self.assertEqual(calls.count('restart zenithgrid-local.service'), 1)
            self.assertEqual(result.returncode, 0)

    def test_a_healthy_check_in_between_resets_the_count(self):
        with tempfile.TemporaryDirectory() as folder:
            self.run_in(folder, ZENITHGRID_WATCHDOG_CONSECUTIVE='3', RECOVERY_AFTER='1')
            self.run_in(folder, ZENITHGRID_WATCHDOG_CONSECUTIVE='3', INITIAL_HEALTHY='1')
            self.run_in(folder, ZENITHGRID_WATCHDOG_CONSECUTIVE='3', RECOVERY_AFTER='1')
            result, calls = self.run_in(folder, ZENITHGRID_WATCHDOG_CONSECUTIVE='3', RECOVERY_AFTER='1')
            self.assertNotIn('restart', calls)
            self.assertIn('unhealthy 2/3, not restarting yet', result.stdout)

    def test_invalid_consecutive_is_rejected_before_external_commands(self):
        for value in ['0', '11', '-1', '01', 'garbage', 'a[$(touch unwanted)]']:
            with self.subTest(value=value):
                result, calls = self.run_watchdog(ZENITHGRID_WATCHDOG_CONSECUTIVE=value)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(calls, '')


if __name__ == '__main__':
    unittest.main()
