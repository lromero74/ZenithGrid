"""The hourly prod plumbing for the third-party contract canaries.

Offline and network-free: these assert the shape of the units and scripts that
run the canaries on fedora (docs/CONTRACT_CANARIES.md). The canaries themselves
are covered by tests/contract/; this file covers the delivery mechanism, where
the failure mode is a check that silently never runs or never alerts.
"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
FEDORA = ROOT / "deployment" / "fedora"
SERVICE = FEDORA / "zenithgrid-contract-canaries.service"
TIMER = FEDORA / "zenithgrid-contract-canaries.timer"
RUNNER_SCRIPT = FEDORA / "run-contract-canaries.sh"
ALERT_SCRIPT = ROOT / "scripts" / "contract-canary-alert.sh"


def directive(text: str, key: str) -> list[str]:
    return [line.split("=", 1)[1] for line in text.splitlines() if line.startswith(key + "=")]


class TestServiceUnit:
    def test_runs_the_canaries_inside_zenith_box(self):
        text = SERVICE.read_text()
        exec_start = " ".join(directive(text, "ExecStart"))

        assert "/usr/bin/distrobox enter --name zenith-box" in exec_start
        assert str(RUNNER_SCRIPT).replace(str(ROOT), "/home/louis/ZenithGrid") in exec_start
        assert "Type=oneshot" in text

    def test_is_a_check_not_a_service(self):
        """It must not be restarted, stopped or ordered by the trading stack."""
        text = SERVICE.read_text()
        joined = " ".join(directive(text, "PartOf") + directive(text, "WantedBy")
                          + directive(text, "After") + directive(text, "Conflicts"))

        assert "zenithgrid.target" not in joined
        assert "zenithgrid-web.service" not in joined
        assert "zenithgrid-trader.service" not in joined

    def test_alert_recipient_file_is_optional(self):
        """A missing host-only env file must not break the check itself."""
        text = SERVICE.read_text()
        assert "EnvironmentFile=-/home/louis/.config/zenithgrid-contract-canaries/env" in text


class TestTimerUnit:
    def test_fires_hourly_and_persists_missed_runs(self):
        text = TIMER.read_text()

        assert directive(text, "OnCalendar") == ["hourly"]
        assert directive(text, "Unit") == ["zenithgrid-contract-canaries.service"]
        assert "WantedBy=timers.target" in text
        assert "Persistent=true" in text

    def test_jitters_so_it_does_not_land_with_the_hourly_hot_path(self):
        assert directive(TIMER.read_text(), "RandomizedDelaySec")


class TestRunScript:
    def test_sources_host_only_mail_config_and_execs_the_alert_script(self):
        script = RUNNER_SCRIPT.read_text()

        assert "cd /home/louis/ZenithGrid" in script
        assert "source backend/.env.banmonitor" in script
        assert "BACKEND_ENV" in script
        assert "exec bash /home/louis/ZenithGrid/scripts/contract-canary-alert.sh" in script


class TestAlertScript:
    def test_requires_the_backend_env_and_never_sources_it(self):
        script = ALERT_SCRIPT.read_text()

        assert ': "${BACKEND_ENV:?BACKEND_ENV required}"' in script
        # .env holds a multi-line PEM, so it is grep-ed, never sourced.
        assert 'get_env() { grep -i -m1 "^$1=" "$BACKEND_ENV"' in script
        assert "source \"$BACKEND_ENV\"" not in script

    def test_turns_on_the_live_switch_for_the_runner(self):
        assert "CONTRACT_LIVE=1" in ALERT_SCRIPT.read_text()

    def test_exits_with_the_runner_code_so_systemd_shows_a_failure(self):
        script = ALERT_SCRIPT.read_text()

        assert 'exit "$RC"' in script
        assert "& RC=0 || RC=$?" in script

    def test_alerts_once_per_incident_and_clears_on_recovery(self):
        script = ALERT_SCRIPT.read_text()

        assert 'if [ -f "$MARKER" ]' in script
        assert "ALERT-SUPPRESSED" in script
        assert 'rm -f "$MARKER"' in script
        # recovery (RC=0) clears the marker and stops there
        assert 'if [ "$RC" -eq 0 ]; then' in script

    def test_missing_recipient_skips_the_email_but_keeps_the_verdict(self):
        script = ALERT_SCRIPT.read_text()

        assert 'if [ -z "$ALERT_TO" ]' in script
        assert "ALERT-SKIPPED" in script

    @pytest.mark.parametrize("mode", ["CONTRACT_ALERT_MARKER", "CONTRACT_JSON_OUT"])
    def test_paths_are_overridable_for_tests_and_hand_runs(self, mode):
        assert mode in ALERT_SCRIPT.read_text()
