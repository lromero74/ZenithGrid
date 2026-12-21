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


def test_linux_app_build_serializes_nuitka_compile():
    source = (ROOT / "deployment" / "build-binary.sh").read_text()
    nuitka_block = source.split('NUITKA_EXTRA_ARGS=""', 1)[1]
    case_tail = nuitka_block.split('case "$(uname -s)" in', 1)[1]
    case_block = case_tail.split("esac", 1)[0]
    linux_arm = case_block.split("Linux*)", 1)[1].split(";;", 1)[0]
    assert 'NUITKA_EXTRA_ARGS="--jobs=1 --low-memory --clang"' in linux_arm


def _app_build_case_block():
    source = (ROOT / "deployment" / "build-binary.sh").read_text()
    nuitka_block = source.split('NUITKA_EXTRA_ARGS=""', 1)[1]
    case_tail = nuitka_block.split('case "$(uname -s)" in', 1)[1]
    return case_tail.split("esac", 1)[0]


def test_windows_app_build_uses_clang_not_msvc_heap_flag():
    windows_arm = _app_build_case_block().split("Windows_NT*)", 1)[1].split(";;", 1)[0]
    assert "--clang" in windows_arm
    source = (ROOT / "deployment" / "build-binary.sh").read_text()
    # The MSVC /Zm heap workaround is gone: clang-cl has no C1002 heap limit.
    assert "/Zm" not in source
    assert "CL=" not in source


def test_windows_verify_redis_launch_avoids_empty_argumentlist_element():
    source = (ROOT / "deployment" / "build-binary.sh").read_text()
    start_process = next(
        line for line in source.splitlines() if "Start-Process redis-server" in line
    )
    # PowerShell 7 Start-Process rejects empty -ArgumentList elements.
    assert "'--save',''" not in start_process
    # The file escapes the quotes for the enclosing bash double-quoted
    # string; PowerShell receives --save "" (empty value, persistence off).
    assert '--save \\"\\"' in start_process


def test_macos_app_build_does_not_force_clang():
    case_block = _app_build_case_block()
    if "Darwin*)" in case_block:
        darwin_arm = case_block.split("Darwin*)", 1)[1].split(";;", 1)[0]
        assert "--clang" not in darwin_arm


def test_installer_binary_build_uses_clang_on_windows_and_linux():
    source = (ROOT / "deployment" / "build-installer-binary.sh").read_text()
    nuitka_block = source.split('NUITKA_EXTRA_ARGS=""', 1)[1]
    case_block = nuitka_block.split('case "$(uname -s)" in', 1)[1].split("esac", 1)[0]
    assert "Windows_NT*" in case_block
    assert "Linux*" in case_block
    assert "--clang" in case_block
    assert "$NUITKA_EXTRA_ARGS" in source


def test_windows_ci_preflights_clang_cl_stl():
    workflow = (ROOT / ".github" / "workflows" / "build-installers.yml").read_text()
    assert "clang-cl" in workflow
    assert "stl_preflight" in workflow
    # windows-latest ships Clang 20 against a VS2026 STL that requires
    # Clang 22+ (STL1000); the Windows leg is pinned to windows-2022.
    assert "windows-2022" in workflow


def test_linux_ci_installs_clang_for_nuitka():
    workflow = (ROOT / ".github" / "workflows" / "build-installers.yml").read_text()
    linux_step = workflow.split("Install system build tools (Linux only)", 1)[1]
    assert "clang" in linux_step.split("\n", 3)[2]


def test_installer_release_publishes_sha256sums():
    workflow = (ROOT / ".github" / "workflows" / "build-installers.yml").read_text()
    release = workflow.split("\n  release:", 1)[1]
    # The installers are unsigned, so the release must carry a SHA256SUMS
    # file buyers can verify downloads against. It is generated over the
    # merged artifacts inside the release job, before the release is
    # created, so the checksums file itself ships as a release asset.
    assert "SHA256SUMS" in release
    assert "sha256sum" in release
    assert release.index("sha256sum") < release.index("gh release create")


def test_workflow_packages_windows_zip_without_the_zip_binary():
    workflow = (ROOT / ".github" / "workflows" / "build-installers.yml").read_text()
    package = workflow.split("Package artifacts")[1].split("Upload artifacts")[0]
    # Git Bash on the Windows image has no `zip` binary; the step must
    # branch to PowerShell's Compress-Archive there and keep zip elsewhere.
    assert 'if [ "$OS_TAG" = "windows" ]' in package
    assert "Compress-Archive" in package
    assert "zip -qr" in package


def test_windows_resource_module_guards():
    # The compiled Windows binary must start and run its periodic jobs:
    # stdlib `resource` is Unix-only, so both RSS call sites guard the import.
    gc_tuning = (ROOT / "backend" / "app" / "services" / "gc_tuning.py").read_text()
    assert "except ImportError" in gc_tuning
    cleanup = (ROOT / "backend" / "app" / "cleanup_jobs.py").read_text()
    assert "except ImportError" in cleanup
    assert 'rss_line = "RSS=unavailable"' in cleanup
