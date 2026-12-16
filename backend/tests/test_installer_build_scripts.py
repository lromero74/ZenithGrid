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


def test_windows_installer_ci_excludes_workspace_from_defender():
    workflow_path = ROOT / ".github" / "workflows" / "build-installers.yml"
    workflow = workflow_path.read_text()
    assert "Add-MpPreference -ExclusionPath $env:GITHUB_WORKSPACE" in workflow
    assert "if: runner.os == 'Windows'" in workflow


def test_binary_build_readme_documents_defender_and_smartscreen():
    readme = (ROOT / "deployment" / "README-binary-build.md").read_text()
    assert "Defender" in readme
    assert "SmartScreen" in readme
