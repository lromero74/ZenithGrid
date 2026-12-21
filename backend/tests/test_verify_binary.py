"""Behavioral tests for the cross-platform standalone-binary verifier."""
import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "verify_binary", ROOT / "deployment" / "verify-binary.py"
)
verify_binary = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify_binary)


class FakeProcess:
    pid = 123
    returncode = None

    def __init__(self, stdout=None):
        self.stdout = stdout
        self.terminated = False

    def poll(self):
        return None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        raise AssertionError("successful verifier should only terminate its Popen handle")


def _args(cwd, *extra):
    return ["--binary", "fake-binary", "--cwd", str(cwd), *extra]


def test_verifier_rejects_non_200_primary_response(tmp_path, monkeypatch):
    proc = FakeProcess()

    def launch(*args, **kwargs):
        kwargs["stdout"].write("http://127.0.0.1:8000/?token=x")
        kwargs["stdout"].flush()
        return proc

    monkeypatch.setattr(verify_binary.subprocess, "Popen", launch)
    monkeypatch.setattr(verify_binary, "_get", lambda *_args, **_kwargs: (404, "missing"))

    result = verify_binary.main(_args(tmp_path, "--url-pattern", r"http://127\.0\.0\.1:[0-9]+/\?token=x",
                                      "--timeout", "1"))

    assert result == 1
    assert proc.terminated


def test_poll_url_success_fetches_primary_response_once(tmp_path, monkeypatch):
    proc = FakeProcess()
    calls = []
    monkeypatch.setattr(verify_binary.subprocess, "Popen", lambda *_args, **_kwargs: proc)

    def get(url, timeout=10):
        calls.append((url, timeout))
        return 200, "healthy"

    monkeypatch.setattr(verify_binary, "_get", get)

    result = verify_binary.main(_args(tmp_path, "--poll-url", "http://127.0.0.1:8000/health",
                                      "--expect-content", "healthy", "--timeout", "2"))

    assert result == 0
    assert len(calls) == 1
    assert calls[0][0] == "http://127.0.0.1:8000/health"
    assert 0 < calls[0][1] <= 2
    assert proc.terminated


def test_url_discovery_and_http_retry_share_timeout_deadline(tmp_path, monkeypatch):
    proc = FakeProcess()
    clock = [0.0]
    poll_calls = [0]

    def launch(*_args, **kwargs):
        proc.stdout = kwargs["stdout"]
        return proc

    def poll_and_publish():
        poll_calls[0] += 1
        if poll_calls[0] == 1:
            proc.stdout.write("http://127.0.0.1:8000/?token=x")
            proc.stdout.flush()
        return None

    proc.poll = poll_and_publish
    monkeypatch.setattr(verify_binary.subprocess, "Popen", launch)
    monkeypatch.setattr(verify_binary.time, "monotonic", lambda: clock[0])

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(verify_binary.time, "sleep", sleep)
    monkeypatch.setattr(verify_binary, "_get", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("not ready")))

    result = verify_binary.main(_args(tmp_path, "--url-pattern", r"http://127\.0\.0\.1:[0-9]+/\?token=x",
                                      "--timeout", "2"))

    assert result == 1
    assert clock[0] <= 2.0
    assert proc.terminated


def test_launch_failure_cleans_temporary_workdir(tmp_path, monkeypatch):
    workdir = tmp_path / "verify-temp"
    workdir.mkdir()
    monkeypatch.setattr(verify_binary.tempfile, "mkdtemp", lambda **_kwargs: str(workdir))

    def fail_to_launch(*_args, **_kwargs):
        raise OSError("executable unavailable")

    monkeypatch.setattr(verify_binary.subprocess, "Popen", fail_to_launch)

    result = verify_binary.main(["--binary", "missing", "--cwd-new-tmp", "--poll-url",
                                 "http://127.0.0.1:8000/health"])

    assert result == 1
    assert not workdir.exists()


class StubbornProcess:
    """A process that survives terminate() and kill(): every wait times out."""

    pid = 456
    returncode = None

    def poll(self):
        return None

    def terminate(self):
        pass

    def kill(self):
        pass

    def wait(self, timeout=None):
        raise verify_binary.subprocess.TimeoutExpired(cmd="fake", timeout=timeout)


def test_verifier_fails_when_verified_process_would_not_die(tmp_path, monkeypatch):
    # Regression (Dec 17, 2026 Windows installer build): the app binary's
    # verify step reported success while the server was still alive, so the
    # packaging step hit a locked zenithgrid.exe, Compress-Archive failed
    # non-terminatingly, and the shipped artifact silently lacked the app
    # zip. A process that cannot be terminated must fail the verification.
    monkeypatch.setattr(verify_binary.subprocess, "Popen",
                        lambda *_args, **_kwargs: StubbornProcess())
    monkeypatch.setattr(verify_binary, "_get", lambda *_args, **_kwargs: (200, "healthy"))

    with pytest.raises(SystemExit) as excinfo:
        verify_binary.main(_args(tmp_path, "--poll-url", "http://127.0.0.1:8000/health",
                                 "--expect-content", "healthy", "--timeout", "2"))

    assert excinfo.value.code != 0


def test_terminate_kills_process_tree_on_windows(monkeypatch):
    # On Windows, Popen.terminate() reaches only the direct child; children
    # of a verified server keep the built executable locked. _terminate must
    # escalate to a tree kill (taskkill /T /F) there.
    calls = []

    class TreeProcess:
        pid = 789
        returncode = None

        def __init__(self):
            self.waits = 0

        def poll(self):
            return None

        def terminate(self):
            pass

        def kill(self):
            raise AssertionError("taskkill should reap the tree before kill() is needed")

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise verify_binary.subprocess.TimeoutExpired(cmd="fake", timeout=timeout)
            return 0

    monkeypatch.setattr(verify_binary.os, "name", "nt")
    monkeypatch.setattr(verify_binary.subprocess, "run",
                        lambda cmd, **_kwargs: calls.append(cmd))

    assert verify_binary._terminate(TreeProcess()) is True
    assert len(calls) == 1
    cmd = calls[0]
    assert cmd[:2] == ["taskkill", "/PID"]
    assert "789" in cmd and "/T" in cmd and "/F" in cmd


def test_verifier_omits_setup_token_from_console(tmp_path, monkeypatch, capsys):
    url = "http://127.0.0.1:12345/?token=example_setup_value"
    monkeypatch.setattr(verify_binary.subprocess, "Popen", lambda *a, **kw: FakeProcess())
    monkeypatch.setattr(verify_binary, "_get", lambda *a, **kw: (200, "wizard"))
    assert verify_binary.main(_args(tmp_path, "--poll-url", url)) == 0
    assert "example_setup_value" not in capsys.readouterr().out
