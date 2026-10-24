"""Tests for watch_warmup.py monitoring script."""
import importlib.util
import json
import os
import sys
from unittest.mock import Mock, patch

# Import the watch_warmup module from scripts
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

spec = importlib.util.spec_from_file_location(
    "watch_warmup", os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "watch_warmup.py")
)
watch_warmup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch_warmup)


class TestSampleHealth:
    """Test remote sampling across the native Lightsail and Fedora layouts."""

    def test_sample_supports_lightsail_system_services_and_native_redis(self):
        payload = {"warmup": {"progress_pct": 10}}
        results = [
            Mock(returncode=0, stdout="2\n"),
            Mock(returncode=0, stdout=json.dumps(payload)),
        ]
        with patch.object(watch_warmup.subprocess, "run", side_effect=results) as run:
            sample = watch_warmup.sample_health("zenithgrid-prod")

        assert sample == {"health": payload, "blocked": 2}
        commands = [call.args[0][-1] for call in run.call_args_list]
        assert "systemctl --user is-active" in commands[0]
        assert "sudo journalctl -u zenithgrid-trader.service" in commands[0]
        assert "command -v distrobox" in commands[1]
        assert "redis-cli -h 127.0.0.1" in commands[1]

    def test_sample_returns_failure_when_either_ssh_query_times_out(self):
        timeout = watch_warmup.subprocess.TimeoutExpired("ssh", 15)
        query_responses = ([timeout], [Mock(returncode=0, stdout="0\n"), timeout])

        for responses in query_responses:
            with patch.object(watch_warmup.subprocess, "run", side_effect=responses):
                assert watch_warmup.sample_health("zenithgrid-prod") is None

    def test_monitor_logs_timeout_as_failed_sample_and_retries(self, tmp_path):
        timeout = watch_warmup.subprocess.TimeoutExpired("ssh", 15)
        valid_line = (
            "12:34 pct=100.0 ready=100/100 warming=0 gap=0 "
            "have=1000/1000 rate=10 eta=0 limits=60 eff=50 429s=0 live_gaps=0 "
            "complete=True eval_done=100 stale=0 blocked/min=0"
        )
        sample_health = Mock(side_effect=[timeout, {"health": {}, "blocked": 0}])
        format_sample = Mock(side_effect=["sample failed", valid_line])

        with (
            patch.object(watch_warmup, "sample_health", sample_health),
            patch.object(watch_warmup, "format_sample", format_sample),
            patch.object(watch_warmup.time, "sleep") as sleep,
        ):
            exit_code = watch_warmup.run("zenithgrid-prod", 60, str(tmp_path / "warmup.log"))

        assert exit_code == 0
        assert sample_health.call_count == 2
        sleep.assert_called_once_with(60)
        assert (tmp_path / "warmup.log").read_text().splitlines() == ["---", "sample failed", valid_line]


class TestParseSample:
    """Test parsing of formatted sample lines."""

    def test_parse_valid_sample(self):
        """Parse a valid formatted sample."""
        line = (
            "12:34 pct=45.5 ready=10/100 parked=7 warming=30 gap=60 "
            "have=500/1000 rate=10 eta=300 "
            "limits=60 eff=50 429s=0 live_gaps=0 "
            "complete=False eval_done=42 stale=3 blocked/min=0 capture_pending=100 pending=50"
        )
        parsed = watch_warmup.parse_sample(line)
        assert parsed is not None
        time, pct, ready, total, gap, limit_429s, live_gaps, complete, eval_done, cp, p, parked = parsed
        assert time == "12:34"
        assert pct == 45.5
        assert ready == 10
        assert total == 100
        assert gap == 60
        assert limit_429s == 0
        assert live_gaps == 0
        assert complete is False
        assert eval_done == 42
        assert cp == 100
        assert p == 50
        assert parked == 7

    def test_parse_complete_true(self):
        """Parse a sample with complete=True."""
        line = (
            "12:34 pct=100.0 ready=100/100 warming=0 gap=0 "
            "have=1000/1000 rate=10 eta=0 "
            "limits=60 eff=50 429s=0 live_gaps=0 "
            "complete=True eval_done=100 stale=0 blocked/min=0 capture_pending=100 pending=50"
        )
        parsed = watch_warmup.parse_sample(line)
        assert parsed is not None
        assert parsed[7] is True

    def test_parse_failed_sample(self):
        """A failed sample line should not parse."""
        line = "12:34 sample failed"
        parsed = watch_warmup.parse_sample(line)
        assert parsed is None

    def test_parse_restart_marker(self):
        """A restart marker line should not parse."""
        line = "---"
        parsed = watch_warmup.parse_sample(line)
        assert parsed is None


class TestDecideExitComplete:
    """Test exit condition 0: COMPLETE."""

    def test_complete_flag_true(self):
        """complete=True should immediately return 0."""
        samples = [
            ("12:00", 50.0, 50, 100, 10, 0, 0, True, 42),
        ]
        assert watch_warmup.decide_exit(samples) == 0

    def test_complete_ready_threshold(self):
        """ready >= total - 41 for 3 consecutive samples should return 0."""
        samples = [
            ("12:00", 50.0, 59, 100, 10, 0, 0, False, 42),
            ("12:01", 51.0, 59, 100, 10, 0, 0, False, 43),
            ("12:02", 52.0, 59, 100, 10, 0, 0, False, 44),
        ]
        assert watch_warmup.decide_exit(samples) == 0

    def test_complete_ready_threshold_edge(self):
        """ready == total - 41 (exactly) should match."""
        samples = [
            ("12:00", 50.0, 59, 100, 10, 0, 0, False, 42),
            ("12:01", 51.0, 59, 100, 10, 0, 0, False, 43),
            ("12:02", 52.0, 59, 100, 10, 0, 0, False, 44),
        ]
        assert watch_warmup.decide_exit(samples) == 0

    def test_complete_ready_one_below_threshold(self):
        """ready == total - 42 (one below) should not trigger."""
        samples = [
            ("12:00", 50.0, 58, 100, 10, 0, 0, False, 42),
            ("12:01", 51.0, 58, 100, 10, 0, 0, False, 43),
            ("12:02", 52.0, 58, 100, 10, 0, 0, False, 44),
        ]
        assert watch_warmup.decide_exit(samples) is None

    def test_complete_needs_three_samples(self):
        """Ready threshold needs 3 consecutive samples."""
        samples = [
            ("12:00", 50.0, 59, 100, 10, 0, 0, False, 42),
            ("12:01", 51.0, 59, 100, 10, 0, 0, False, 43),
        ]
        assert watch_warmup.decide_exit(samples) is None


class TestDecideExitEvaluationStalled:
    """Test exit condition 4: EVALUATION STALLED."""

    def test_eval_done_unchanged_10_samples(self):
        """eval_done unchanged for 10 samples should return 4."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 0, False, 42),
            ("12:01", 11.0, 6, 100, 10, 0, 0, False, 42),
            ("12:02", 12.0, 7, 100, 10, 0, 0, False, 42),
            ("12:03", 13.0, 8, 100, 10, 0, 0, False, 42),
            ("12:04", 14.0, 9, 100, 10, 0, 0, False, 42),
            ("12:05", 15.0, 10, 100, 10, 0, 0, False, 42),
            ("12:06", 16.0, 11, 100, 10, 0, 0, False, 42),
            ("12:07", 17.0, 12, 100, 10, 0, 0, False, 42),
            ("12:08", 18.0, 13, 100, 10, 0, 0, False, 42),
            ("12:09", 19.0, 14, 100, 10, 0, 0, False, 42),
        ]
        assert watch_warmup.decide_exit(samples) == 4

    def test_eval_done_changes_no_stall(self):
        """eval_done changing should not trigger stall condition."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 0, False, 42),
            ("12:01", 11.0, 6, 100, 10, 0, 0, False, 42),
            ("12:02", 12.0, 7, 100, 10, 0, 0, False, 42),
            ("12:03", 13.0, 8, 100, 10, 0, 0, False, 42),
            ("12:04", 14.0, 9, 100, 10, 0, 0, False, 42),
            ("12:05", 15.0, 10, 100, 10, 0, 0, False, 42),
            ("12:06", 16.0, 11, 100, 10, 0, 0, False, 42),
            ("12:07", 17.0, 12, 100, 10, 0, 0, False, 42),
            ("12:08", 18.0, 13, 100, 10, 0, 0, False, 42),
            ("12:09", 19.0, 14, 100, 10, 0, 0, False, 43),
        ]
        assert watch_warmup.decide_exit(samples) is None

    def test_eval_done_needs_10_samples(self):
        """Stall requires 10 samples."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 0, False, 42),
            ("12:01", 11.0, 6, 100, 10, 0, 0, False, 42),
            ("12:02", 12.0, 7, 100, 10, 0, 0, False, 42),
            ("12:03", 13.0, 8, 100, 10, 0, 0, False, 42),
            ("12:04", 14.0, 9, 100, 10, 0, 0, False, 42),
        ]
        assert watch_warmup.decide_exit(samples) is None


class TestDecideExit429s:
    """Test exit condition 3: 429s > 0."""

    def test_429s_positive(self):
        """rate_limit_events > 0 should return 3."""
        samples = [
            ("12:00", 50.0, 50, 100, 10, 1, 0, False, 42),
        ]
        assert watch_warmup.decide_exit(samples) == 3

    def test_429s_zero(self):
        """rate_limit_events == 0 should not trigger."""
        samples = [
            ("12:00", 50.0, 50, 100, 10, 0, 0, False, 42),
        ]
        assert watch_warmup.decide_exit(samples) is None


class TestDecideExitLiveGaps:
    """Test exit condition 3: live_gaps > 0 for 10 samples."""

    def test_live_gaps_10_samples(self):
        """live_gaps > 0 for 10 samples should return 3."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 1, False, 42),
            ("12:01", 11.0, 6, 100, 10, 0, 1, False, 43),
            ("12:02", 12.0, 7, 100, 10, 0, 1, False, 44),
            ("12:03", 13.0, 8, 100, 10, 0, 1, False, 45),
            ("12:04", 14.0, 9, 100, 10, 0, 1, False, 46),
            ("12:05", 15.0, 10, 100, 10, 0, 1, False, 47),
            ("12:06", 16.0, 11, 100, 10, 0, 1, False, 48),
            ("12:07", 17.0, 12, 100, 10, 0, 1, False, 49),
            ("12:08", 18.0, 13, 100, 10, 0, 1, False, 50),
            ("12:09", 19.0, 14, 100, 10, 0, 1, False, 51),
        ]
        assert watch_warmup.decide_exit(samples) == 3

    def test_live_gaps_one_zero_no_alert(self):
        """One sample with live_gaps=0 should not trigger."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 1, False, 42),
            ("12:01", 11.0, 6, 100, 10, 0, 1, False, 43),
            ("12:02", 12.0, 7, 100, 10, 0, 1, False, 44),
            ("12:03", 13.0, 8, 100, 10, 0, 1, False, 45),
            ("12:04", 14.0, 9, 100, 10, 0, 1, False, 46),
            ("12:05", 15.0, 10, 100, 10, 0, 1, False, 47),
            ("12:06", 16.0, 11, 100, 10, 0, 1, False, 48),
            ("12:07", 17.0, 12, 100, 10, 0, 1, False, 49),
            ("12:08", 18.0, 13, 100, 10, 0, 1, False, 50),
            ("12:09", 19.0, 14, 100, 10, 0, 0, False, 51),
        ]
        assert watch_warmup.decide_exit(samples) is None


class TestDecideExitRegression:
    """Test exit condition 3: progress below (peak - 10) for 3 samples (after gap settle)."""

    def test_progress_regression_3_samples(self):
        """Progress below peak - 10 for 3 samples should return 3 (gaps already settled)."""
        samples = [
            ("12:00", 50.0, 5, 100, 10, 0, 0, False, 42),
            ("12:01", 55.0, 6, 100, 10, 0, 0, False, 42),
            ("12:02", 60.0, 7, 100, 10, 0, 0, False, 42),  # peak post-settle is 60
            ("12:03", 45.0, 8, 100, 10, 0, 0, False, 42),  # 45 < 60 - 10
            ("12:04", 45.0, 9, 100, 10, 0, 0, False, 42),  # 45 < 60 - 10
            ("12:05", 45.0, 10, 100, 10, 0, 0, False, 42),  # 45 < 60 - 10
        ]
        assert watch_warmup.decide_exit(samples) == 3

    def test_progress_single_dip_no_alert(self):
        """A single-sample dip should not fire."""
        samples = [
            ("12:00", 50.0, 5, 100, 10, 0, 0, False, 42),
            ("12:01", 55.0, 6, 100, 10, 0, 0, False, 42),
            ("12:02", 60.0, 7, 100, 10, 0, 0, False, 42),  # peak post-settle is 60
            ("12:03", 45.0, 8, 100, 10, 0, 0, False, 42),  # 45 < 60 - 10
            ("12:04", 50.0, 9, 100, 10, 0, 0, False, 42),  # recovery
        ]
        assert watch_warmup.decide_exit(samples) is None

    def test_progress_recovery_no_alert(self):
        """Recovery from regression before 3 samples should not fire."""
        samples = [
            ("12:00", 50.0, 5, 100, 10, 0, 0, False, 42),
            ("12:01", 60.0, 6, 100, 10, 0, 0, False, 42),
            ("12:02", 45.0, 7, 100, 10, 0, 0, False, 42),
            ("12:03", 55.0, 8, 100, 10, 0, 0, False, 42),
        ]
        assert watch_warmup.decide_exit(samples) is None

    def test_post_restart_gap_drain_no_regression_alert(self):
        """Post-restart gap draining: progress falls while draining (gaps > 100), no alert."""
        # Exact trace from spec: pct 72.6, 65.9, 48.8, 47.5, 47.4 while gaps 993, 1323, 1200, 1109, 991
        # First sample has gap=1323 > 100, so it's not settled yet.
        # Only check regression after a sample with gap <= 100.
        samples = [
            ("12:00", 72.6, 50, 100, 1323, 0, 0, False, 42),  # draining starts, gap > 100
            ("12:01", 65.9, 51, 100, 1200, 0, 0, False, 42),  # still > 100
            ("12:02", 48.8, 52, 100, 1109, 0, 0, False, 42),  # still > 100
            ("12:03", 47.5, 53, 100, 993, 0, 0, False, 42),   # still > 100
            ("12:04", 47.4, 54, 100, 100, 0, 0, False, 42),   # gap <= 100, settled!
        ]
        # Regression logic only applies after settled (after sample at index 4).
        # There's only 1 sample after settled, not enough to trigger regression.
        assert watch_warmup.decide_exit(samples) is None

    def test_post_restart_with_settled_then_regression(self):
        """After gaps settle, regression should fire on subsequent samples."""
        samples = [
            ("12:00", 72.6, 50, 100, 1323, 0, 0, False, 42),
            ("12:01", 65.9, 51, 100, 1200, 0, 0, False, 42),
            ("12:02", 48.8, 52, 100, 1109, 0, 0, False, 42),
            ("12:03", 47.5, 53, 100, 993, 0, 0, False, 42),
            ("12:04", 50.0, 54, 100, 50, 0, 0, False, 42),    # gap <= 100, settled
            ("12:05", 55.0, 55, 100, 40, 0, 0, False, 42),    # peak post-settle is 55
            ("12:06", 40.0, 56, 100, 30, 0, 0, False, 42),    # 40 < 55 - 10
            ("12:07", 40.0, 57, 100, 20, 0, 0, False, 42),    # 40 < 55 - 10
            ("12:08", 40.0, 58, 100, 10, 0, 0, False, 42),    # 40 < 55 - 10
        ]
        assert watch_warmup.decide_exit(samples) == 3


class TestDecideExitGapsNotDraining:
    """Test exit condition 3: gaps > 100 for 10 samples and not decreasing."""

    def test_gaps_high_not_draining(self):
        """gaps > 100 for 20 samples with no decrease should return 3."""
        samples = [
            (f"12:{i:02d}", 10.0 + i, 5 + i, 100, 150, 0, 0, False, 42 + i)
            for i in range(20)
        ]
        assert watch_warmup.decide_exit(samples) == 3

    def test_post_restart_gap_fluctuation_within_20_samples_no_alert(self):
        """Real 2026-09-28 13:22-13:32 trace: restart gaps fluctuate
        (424 -> 304 -> 655) while draining; 10 samples must not alert."""
        gaps = [993, 870, 760, 640, 520, 424, 380, 304, 470, 655]
        samples = [
            (f"13:{22 + i:02d}", 55.0 + i, 2400 + i, 3224, g, 0, 0, False, 1000 + 400 * i)
            for i, g in enumerate(gaps)
        ]
        assert watch_warmup.decide_exit(samples) is None

    def test_gaps_draining_no_alert(self):
        """gaps draining (decreasing) should not alert."""
        samples = [
            ("12:00", 10.0, 5, 100, 1200, 0, 0, False, 42),  # high initial
            ("12:01", 11.0, 6, 100, 1100, 0, 0, False, 43),
            ("12:02", 12.0, 7, 100, 1000, 0, 0, False, 44),
            ("12:03", 13.0, 8, 100, 900, 0, 0, False, 45),
            ("12:04", 14.0, 9, 100, 800, 0, 0, False, 46),
            ("12:05", 15.0, 10, 100, 700, 0, 0, False, 47),
            ("12:06", 16.0, 11, 100, 600, 0, 0, False, 48),
            ("12:07", 17.0, 12, 100, 500, 0, 0, False, 49),
            ("12:08", 18.0, 13, 100, 400, 0, 0, False, 50),
            ("12:09", 19.0, 14, 100, 300, 0, 0, False, 51),
        ]
        assert watch_warmup.decide_exit(samples) is None

    def test_gaps_post_restart_no_alert(self):
        """A post-restart trace with gaps draining should not fire."""
        # This is the key scenario: after restart, gaps start high (1200) and drain to 300.
        # This simulates: restart marker, then 10 samples of draining gaps.
        samples = [
            ("12:00", 10.0, 5, 100, 1200, 0, 0, False, 42),
            ("12:01", 11.0, 6, 100, 1100, 0, 0, False, 43),
            ("12:02", 12.0, 7, 100, 1000, 0, 0, False, 44),
            ("12:03", 13.0, 8, 100, 900, 0, 0, False, 45),
            ("12:04", 14.0, 9, 100, 800, 0, 0, False, 46),
            ("12:05", 15.0, 10, 100, 700, 0, 0, False, 47),
            ("12:06", 16.0, 11, 100, 600, 0, 0, False, 48),
            ("12:07", 17.0, 12, 100, 500, 0, 0, False, 49),
            ("12:08", 18.0, 13, 100, 400, 0, 0, False, 50),
            ("12:09", 19.0, 14, 100, 300, 0, 0, False, 51),
        ]
        assert watch_warmup.decide_exit(samples) is None


class TestDecideExitPlateau:
    """Test exit condition 2: PLATEAU (no new peak for 45 samples)."""

    def test_plateau_no_peak_45_samples(self):
        """No new peak in last 15 vs prior 30 samples should return 2."""
        # Create 45 samples: first 30 have peak 50, last 15 have peak 40
        # But keep pct >= 40 (peak-10) to avoid regression alert
        samples = []
        for i in range(30):
            samples.append(("12:00", 50.0 - (i % 10), 5 + i, 100, 10, 0, 0, False, 42 + i))
        for i in range(15):
            # Keep pct >= 40 (50 - 10) so regression doesn't fire
            samples.append(("12:00", 40.0 + (i % 5), 35 + i, 100, 10, 0, 0, False, 72 + i))
        assert watch_warmup.decide_exit(samples) == 2

    def test_plateau_new_peak_no_alert(self):
        """A new peak in last 15 samples should not trigger."""
        samples = []
        for i in range(30):
            samples.append(("12:00", 50.0 - (i % 10), 5 + i, 100, 10, 0, 0, False, 42 + i))
        for i in range(15):
            samples.append(("12:00", 50.0 + i, 35 + i, 100, 10, 0, 0, False, 72 + i))  # new peak
        assert watch_warmup.decide_exit(samples) is None

    def test_plateau_needs_45_samples(self):
        """Plateau requires 45 samples."""
        samples = []
        for i in range(30):
            samples.append(("12:00", 50.0, 5 + i, 100, 10, 0, 0, False, 42 + i))
        assert watch_warmup.decide_exit(samples) is None


class TestParkedDisplay:
    """The watch line shows ready% and the parked-exempt count side by side."""

    def _health(self, parked):
        return {
            "health": {
                "warmup": {
                    "progress_pct": 99.9, "series_ready": 2900, "series_total": 2900,
                    "series_warming": 0, "series_gap": 0, "series_parked_exempt": parked,
                    "candles_have": 100, "candles_needed": 100,
                    "rate_candles_per_minute": 1.0, "eta_seconds": 0,
                    "complete": True,
                },
                "rest_budget": {
                    "owner_limits": 60, "effective_max_requests_per_minute": 50,
                    "rate_limit_events": 0,
                },
                "repair": {"active_live_gap_count": 0},
                "shadow_evaluation": {
                    "completed": 42, "stale": 0, "capture_pending": 100, "pending": 50,
                },
            },
            "blocked": 0,
        }

    def test_format_shows_ready_pct_and_parked_count(self):
        line = watch_warmup.format_sample(self._health(300))
        assert "pct=99.9" in line
        assert "parked=300" in line

    def test_format_defaults_parked_to_zero_for_old_health(self):
        health = self._health(0)
        del health["health"]["warmup"]["series_parked_exempt"]
        assert "parked=0" in watch_warmup.format_sample(health)

    def test_parse_round_trips_parked(self):
        line = watch_warmup.format_sample(self._health(300))
        assert watch_warmup.parse_sample(line)[-1] == 300

    def test_parse_old_line_without_parked(self):
        line = (
            "12:34 pct=45.5 ready=10/100 warming=30 gap=60 "
            "have=500/1000 rate=10 eta=300 "
            "limits=60 eff=50 429s=0 live_gaps=0 "
            "complete=False eval_done=42 stale=3 blocked/min=0 capture_pending=100 pending=50"
        )
        assert watch_warmup.parse_sample(line)[-1] is None


class TestDecideExitEmpty:
    """Test edge case: empty samples."""

    def test_empty_samples(self):
        """Empty samples list should return None (keep watching)."""
        assert watch_warmup.decide_exit([]) is None


class TestBacklogGrowingCondition:
    """Test exit condition: EVALUATION BACKLOG GROWING."""

    def test_backlog_growing_5_samples_above_2000(self):
        """capture_pending increasing for 5 samples and above 2000 should return 4."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 0, False, 42, 1500, 100),
            ("12:01", 11.0, 6, 100, 10, 0, 0, False, 42, 1700, 100),
            ("12:02", 12.0, 7, 100, 10, 0, 0, False, 42, 1900, 100),
            ("12:03", 13.0, 8, 100, 10, 0, 0, False, 42, 2100, 100),
            ("12:04", 14.0, 9, 100, 10, 0, 0, False, 42, 2300, 100),
        ]
        assert watch_warmup.decide_exit(samples) == 4

    def test_backlog_at_40000(self):
        """capture_pending >= 40000 in any sample should return 4."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 0, False, 42, 39000, 100),
            ("12:01", 11.0, 6, 100, 10, 0, 0, False, 42, 40000, 100),
        ]
        assert watch_warmup.decide_exit(samples) == 4

    def test_backlog_exactly_40000(self):
        """capture_pending exactly 40000 should return 4."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 0, False, 42, 40000, 100),
        ]
        assert watch_warmup.decide_exit(samples) == 4

    def test_backlog_transient_spike_drains(self):
        """A spike that drains should not trigger backlog alert."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 0, False, 42, 2500, 100),
            ("12:01", 11.0, 6, 100, 10, 0, 0, False, 42, 2400, 100),  # decreasing
            ("12:02", 12.0, 7, 100, 10, 0, 0, False, 42, 2200, 100),  # decreasing
            ("12:03", 13.0, 8, 100, 10, 0, 0, False, 42, 2000, 100),  # decreasing back to 2000
            ("12:04", 14.0, 9, 100, 10, 0, 0, False, 42, 1800, 100),  # below threshold
        ]
        assert watch_warmup.decide_exit(samples) is None

    def test_backlog_below_2000_no_alert(self):
        """capture_pending below 2000 should not trigger even if increasing."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 0, False, 42, 500, 100),
            ("12:01", 11.0, 6, 100, 10, 0, 0, False, 42, 600, 100),
            ("12:02", 12.0, 7, 100, 10, 0, 0, False, 42, 700, 100),
            ("12:03", 13.0, 8, 100, 10, 0, 0, False, 42, 800, 100),
            ("12:04", 14.0, 9, 100, 10, 0, 0, False, 42, 900, 100),
        ]
        assert watch_warmup.decide_exit(samples) is None

    def test_backlog_decreasing_then_increasing_no_alert(self):
        """If backlog decreases at any point, no alert even if later increasing."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 0, False, 42, 2500, 100),
            ("12:01", 11.0, 6, 100, 10, 0, 0, False, 42, 2600, 100),
            ("12:02", 12.0, 7, 100, 10, 0, 0, False, 42, 2500, 100),  # decreased
            ("12:03", 13.0, 8, 100, 10, 0, 0, False, 42, 2600, 100),  # increased again
            ("12:04", 14.0, 9, 100, 10, 0, 0, False, 42, 2700, 100),  # increased
        ]
        # Should not alert because one sample decreased
        assert watch_warmup.decide_exit(samples) is None

    def test_backlog_old_format_no_fields(self):
        """Old format lines without capture_pending/pending should not trigger backlog alert."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 0, False, 42, None, None),
            ("12:01", 11.0, 6, 100, 10, 0, 0, False, 42, None, None),
            ("12:02", 12.0, 7, 100, 10, 0, 0, False, 42, None, None),
            ("12:03", 13.0, 8, 100, 10, 0, 0, False, 42, None, None),
            ("12:04", 14.0, 9, 100, 10, 0, 0, False, 42, None, None),
        ]
        assert watch_warmup.decide_exit(samples) is None

    def test_backlog_40000_overrides_2000_threshold(self):
        """At 40000, should alert immediately regardless of sample count."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 0, False, 42, 1500, 100),  # below 2000
            ("12:01", 11.0, 6, 100, 10, 0, 0, False, 42, 40000, 100),  # hit limit
        ]
        assert watch_warmup.decide_exit(samples) == 4

    def test_backlog_exactly_2000_needs_5_increasing_samples(self):
        """capture_pending exactly 2000 and increasing for 5 samples should alert."""
        samples = [
            ("12:00", 10.0, 5, 100, 10, 0, 0, False, 42, 2000, 100),
            ("12:01", 11.0, 6, 100, 10, 0, 0, False, 42, 2100, 100),
            ("12:02", 12.0, 7, 100, 10, 0, 0, False, 42, 2200, 100),
            ("12:03", 13.0, 8, 100, 10, 0, 0, False, 42, 2300, 100),
            ("12:04", 14.0, 9, 100, 10, 0, 0, False, 42, 2400, 100),
        ]
        assert watch_warmup.decide_exit(samples) == 4
