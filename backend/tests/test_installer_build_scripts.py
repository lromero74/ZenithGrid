"""Offline regression tests for portable installer build tooling."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_build_scripts_install_through_venv_python():
    for name in ("build-binary.sh", "build-installer-binary.sh"):
        source = (ROOT / "deployment" / name).read_text()
        assert '"$VENV_PY" -m pip install' in source
        assert '"$VENV_PIP" install' not in source


def test_build_scripts_delegate_binary_smoke_checks_to_cross_platform_verifier():
    for name in ("build-binary.sh", "build-installer-binary.sh"):
        source = (ROOT / "deployment" / name).read_text()
        assert '"$VENV_PY" "$REPO_ROOT/deployment/verify-binary.py"' in source
