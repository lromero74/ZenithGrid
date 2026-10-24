"""The off-host shipper must allow the measured Python trader startup time."""

import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


def test_lightsail_verifier_waits_past_twelve_failed_probes(tmp_path):
    shipper = (ROOT / "deployment" / "ship-lightsail.sh").read_text(encoding="utf-8")
    assert 'HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-420}"' in shipper
    marker = (
        'ssh "$SSH_TARGET" bash -s -- "$MODE" "$VERSION" '
        '"$HEALTH_TIMEOUT_SECONDS" <<\'REMOTE\'\n'
    )
    remote_start = shipper.index(marker) + len(marker)
    remote_end = shipper.index("\nREMOTE\n", remote_start)
    remote_verifier = shipper[remote_start:remote_end]

    stubs = tmp_path / "bin"
    stubs.mkdir()
    attempts = tmp_path / "trader-attempts"
    (stubs / "systemctl").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (stubs / "sleep").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (stubs / "journalctl").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (stubs / "curl").write_text(
        "#!/bin/sh\n"
        "case \"$*\" in\n"
        "  *8100*) printf '{\"process_role\":\"web\",\"version\":\"v3.63.34\"}\\n' ;;\n"
        "  *8101*)\n"
        f"    count=$(cat '{attempts}' 2>/dev/null || printf 0)\n"
        "    count=$((count + 1))\n"
        f"    printf '%s' \"$count\" > '{attempts}'\n"
        "    if [ \"$count\" -le 13 ]; then exit 22; fi\n"
        "    printf '{\"process_role\":\"trader\",\"version\":\"v3.63.34\"}\\n' ;;\n"
        "  *) exit 22 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    for executable in stubs.iterdir():
        executable.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{stubs}:/opt/homebrew/bin:/usr/bin:/bin"
    result = subprocess.run(
        ["bash", "-s", "--", "--app-only", "v3.63.34", "420"],
        input=remote_verifier,
        text=True,
        capture_output=True,
        env=env,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert attempts.read_text(encoding="utf-8") == "14"
