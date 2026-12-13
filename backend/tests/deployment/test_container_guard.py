"""Container-guard tests. All external commands are stubbed; no real services.

Gap (prod incident 2026-11-26): a host `dnf update -y` desynced podman/crun.
`podman ps` still said the container was up, but `podman exec`/`distrobox enter`
failed, the orphaned postmaster answered "the database system is in recovery
mode", and the trader latched failed for 20+ minutes. HTTP health alone could not
see it (web kept answering 200). The guard recycles zenith-box ONLY when the
container is decisively not enterable (wedged or not running at all), never on
HTTP health.

The lock/state paths, the probe-retry sleep and the post-recycle enter timeout are
overridable through ZENITHGRID_CONTAINER_GUARD_* environment variables so these
tests run against a temp directory and finish instantly.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[3] / "deployment" / "zenithgrid-container-guard.sh"

# One stub body serves every faked command (podman, systemctl, date, sleep, flock);
# it dispatches on the name it was invoked as and appends each call to STUB_DIR/calls.
STUB = r'''#!/usr/bin/env python3
import os, pathlib, sys
root = pathlib.Path(os.environ['STUB_DIR'])
command = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
with (root / 'calls').open('a') as f:
    f.write(command + ' ' + ' '.join(args) + '\n')

if command == 'podman':
    if args[:2] == ['exec', 'zenith-box']:
        counter = root / 'exec_probes'
        probes = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(probes))
        sys.exit(0 if probes > int(os.environ.get('EXEC_FAILURES', '0')) else 1)
    if args[:1] == ['inspect']:
        rc = int(os.environ.get('INSPECT_RC', '0'))
        if rc == 0:
            print(os.environ.get('CONTAINER_STATE', 'running'))
        sys.exit(rc)
    if args[:1] == ['start']:
        sys.exit(int(os.environ.get('PODMAN_START_RC', '0')))
    if args[:1] == ['stop']:
        sys.exit(int(os.environ.get('PODMAN_STOP_RC', '0')))
elif command == 'systemctl':
    fail_on = os.environ.get('SYSTEMCTL_FAIL_ON')
    sys.exit(1 if fail_on and fail_on in ' '.join(args) else 0)
elif command == 'date':
    print(os.environ.get('NOW', '1700000000'))
elif command == 'flock':
    sys.exit(int(os.environ.get('FLOCK_RC', '0')))
elif command == 'sleep':
    pass
else:
    sys.exit('Forbidden external command: ' + command)
'''

NOW = 1700000000
STOP_STACK = 'systemctl --user stop zenithgrid-web zenithgrid-trader'
RESET_FAILED = (
    'systemctl --user reset-failed zenithgrid.target zenithgrid-postgres.service '
    'zenithgrid-redis.service zenithgrid-web.service zenithgrid-trader.service'
)
START_TARGET = 'systemctl --user start zenithgrid.target'


class ContainerGuardTests(unittest.TestCase):
    def run_guard(self, state_entries=None, **overrides):
        """One guard run. Returns (result, calls, state_lines, lock_exists)."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            bindir = root / 'bin'
            bindir.mkdir()
            for command in ['podman', 'systemctl', 'date', 'sleep', 'flock']:
                path = bindir / command
                path.write_text(STUB)
                path.chmod(0o755)
            state = root / 'recycles'
            lock = root / 'guard.lock'
            if state_entries is not None:
                state.write_text(''.join(f'{stamp}\n' for stamp in state_entries))
            env = {
                **os.environ,
                'STUB_DIR': folder,
                'ZENITHGRID_CONTAINER_GUARD_STATE': str(state),
                'ZENITHGRID_CONTAINER_GUARD_LOCK': str(lock),
                'PATH': str(bindir) + os.pathsep + os.environ['PATH'],
                **overrides,
            }
            result = subprocess.run(
                ['bash', str(SCRIPT)], env=env, text=True, capture_output=True, timeout=60,
            )
            calls = (root / 'calls').read_text() if (root / 'calls').exists() else ''
            state_lines = state.read_text().splitlines() if state.exists() else None
            return result, calls, state_lines, lock.exists()

    def test_healthy_container_takes_no_action(self):
        result, calls, state_lines, _ = self.run_guard(EXEC_FAILURES='0')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls.count('podman exec zenith-box /bin/true'), 1)
        self.assertNotIn('podman stop', calls)
        self.assertNotIn('podman start', calls)
        self.assertNotIn('podman inspect', calls)
        self.assertNotIn('systemctl', calls)
        self.assertIsNone(state_lines)

    def test_single_failed_probe_then_success_does_not_recycle(self):
        """A transient probe failure (operator restart racing the timer) must not
        recycle the shared container."""
        result, calls, state_lines, _ = self.run_guard(EXEC_FAILURES='1')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls.count('sleep 5'), 1)
        self.assertEqual(calls.count('podman exec zenith-box /bin/true'), 2)
        self.assertNotIn('podman stop', calls)
        self.assertNotIn('podman start', calls)
        self.assertNotIn('systemctl', calls)
        self.assertIsNone(state_lines)

    def test_wedged_running_container_recycles_once_then_restarts_the_stack(self):
        result, calls, state_lines, _ = self.run_guard(EXEC_FAILURES='2')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls.count('podman stop zenith-box'), 1)
        self.assertEqual(calls.count('podman start zenith-box'), 1)
        self.assertEqual(calls.count(STOP_STACK), 1)
        self.assertEqual(calls.count(RESET_FAILED), 1)
        self.assertEqual(calls.count(START_TARGET), 1)
        self.assertEqual(state_lines, [str(NOW)])
        self.assertIn('recycled and restarted zenithgrid.target', result.stdout)

    def test_recycle_stops_web_and_trader_before_the_container_then_starts_target_last(self):
        _, calls, _, _ = self.run_guard(EXEC_FAILURES='2')
        order = calls.splitlines()
        stop_stack = order.index(STOP_STACK)
        stop_box = order.index('podman stop zenith-box')
        start_box = order.index('podman start zenith-box')
        reset_failed = order.index(RESET_FAILED)
        start_target = order.index(START_TARGET)
        self.assertLess(stop_stack, stop_box)
        self.assertLess(stop_box, start_box)
        self.assertLess(start_box, reset_failed)
        self.assertLess(reset_failed, start_target)

    def test_not_running_container_is_recycled(self):
        """A crashed or OOM-killed container (podman state exited/stopped/created)
        is not enterable, so the guard brings it back exactly like a wedged one."""
        for state in ('exited', 'stopped', 'created'):
            with self.subTest(state=state):
                result, calls, state_lines, _ = self.run_guard(
                    EXEC_FAILURES='2', CONTAINER_STATE=state)
                self.assertEqual(result.returncode, 0)
                self.assertIn(f'podman state={state}', result.stdout)
                self.assertEqual(calls.count('podman start zenith-box'), 1)
                self.assertEqual(calls.count(START_TARGET), 1)
                self.assertEqual(state_lines, [str(NOW)])

    def test_not_running_container_consumes_a_rate_limit_slot(self):
        recent = [NOW - 100]
        result, _, state_lines, _ = self.run_guard(
            state_entries=recent, EXEC_FAILURES='2', CONTAINER_STATE='exited')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(state_lines, [str(NOW - 100), str(NOW)])

    def test_not_running_container_with_the_rate_limit_full_refuses_with_critical(self):
        recent = [NOW - 100, NOW - 200, NOW - 300]
        result, calls, state_lines, _ = self.run_guard(
            state_entries=recent, EXEC_FAILURES='999', CONTAINER_STATE='exited')
        self.assertEqual(result.returncode, 1)
        self.assertIn('CRITICAL', result.stdout)
        self.assertNotIn('podman stop', calls)
        self.assertNotIn('podman start', calls)
        self.assertEqual(state_lines, [str(stamp) for stamp in recent])

    def test_unreadable_container_state_is_recycled_as_unknown(self):
        """podman inspect failing (non-zero, no output) is reported as state=unknown
        and the container is still recycled."""
        result, calls, state_lines, _ = self.run_guard(
            EXEC_FAILURES='2', INSPECT_RC='1')
        self.assertEqual(result.returncode, 0)
        self.assertIn('podman inspect zenith-box', calls)
        self.assertIn('podman state=unknown', result.stdout)
        self.assertEqual(calls.count('podman stop zenith-box'), 1)
        self.assertEqual(calls.count('podman start zenith-box'), 1)
        self.assertEqual(state_lines, [str(NOW)])

    def test_fourth_recycle_within_an_hour_refuses_with_critical(self):
        recent = [NOW - 100, NOW - 200, NOW - 300]
        result, calls, state_lines, _ = self.run_guard(state_entries=recent, EXEC_FAILURES='999')
        self.assertEqual(result.returncode, 1)
        self.assertIn('CRITICAL', result.stdout)
        self.assertIn('3 recycles in the last hour', result.stdout)
        self.assertNotIn('podman stop', calls)
        self.assertNotIn('podman start', calls)
        self.assertNotIn('systemctl', calls)
        self.assertEqual(state_lines, [str(stamp) for stamp in recent])

    def test_old_recycles_outside_the_hour_do_not_count(self):
        old = [NOW - 4000, NOW - 5000, NOW - 6000]
        result, calls, state_lines, _ = self.run_guard(state_entries=old, EXEC_FAILURES='2')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls.count('podman stop zenith-box'), 1)
        self.assertEqual(state_lines[-1], str(NOW))

    def test_podman_start_failure_reports_critical(self):
        result, calls, _, _ = self.run_guard(EXEC_FAILURES='999', PODMAN_START_RC='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('CRITICAL', result.stdout)
        self.assertNotIn(START_TARGET, calls)

    def test_container_still_unenterable_after_recycle_reports_critical(self):
        result, calls, _, _ = self.run_guard(EXEC_FAILURES='999')
        self.assertEqual(result.returncode, 1)
        self.assertIn('CRITICAL', result.stdout)
        self.assertIn('still not enterable', result.stdout)
        self.assertEqual(calls.count('podman start zenith-box'), 1)
        self.assertNotIn(START_TARGET, calls)

    def test_target_start_failure_after_recycle_reports_critical_and_fails(self):
        """A recycled container whose stack did not come back is not a success."""
        result, calls, state_lines, _ = self.run_guard(
            EXEC_FAILURES='2', SYSTEMCTL_FAIL_ON='start zenithgrid.target')
        self.assertEqual(result.returncode, 1)
        self.assertIn('CRITICAL', result.stdout)
        self.assertIn('zenithgrid.target', result.stdout)
        self.assertEqual(calls.count(START_TARGET), 1)
        self.assertNotIn('recycled and restarted', result.stdout)
        self.assertEqual(state_lines, [str(NOW)])

    def test_overlapping_run_exits_without_probing(self):
        result, calls, _, _ = self.run_guard(FLOCK_RC='1')
        self.assertEqual(result.returncode, 0)
        self.assertIn('flock -n 9', calls)
        self.assertNotIn('podman', calls)

    def test_lock_and_state_paths_are_overridable(self):
        result, _, state_lines, lock_exists = self.run_guard(EXEC_FAILURES='2')
        self.assertEqual(result.returncode, 0)
        self.assertTrue(lock_exists)
        self.assertEqual(state_lines, [str(NOW)])

    def test_probe_retry_sleep_defaults_to_five_seconds_and_is_overridable(self):
        _, default_calls, _, _ = self.run_guard(EXEC_FAILURES='1')
        self.assertEqual(default_calls.count('sleep 5'), 1)
        _, fast_calls, _, _ = self.run_guard(
            EXEC_FAILURES='1', ZENITHGRID_CONTAINER_GUARD_PROBE_RETRY_SECONDS='7')
        self.assertEqual(fast_calls.count('sleep 7'), 1)
        self.assertNotIn('sleep 5', fast_calls)

    def test_enter_timeout_defaults_to_thirty_seconds_and_is_overridable(self):
        _, default_calls, _, _ = self.run_guard(EXEC_FAILURES='999')
        self.assertEqual(default_calls.count('sleep 1'), 30)
        result, fast_calls, _, _ = self.run_guard(
            EXEC_FAILURES='999', ZENITHGRID_CONTAINER_GUARD_ENTER_TIMEOUT_SECONDS='3')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(fast_calls.count('sleep 1'), 3)
        self.assertIn('still not enterable', result.stdout)


if __name__ == '__main__':
    unittest.main()
