"""The fedora-build workflow must build on the host runner only for trusted
refs, mirror the ship-rust gates exactly, and stage without activating."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github" / "workflows" / "fedora-build.yml"


def _workflow():
    return WORKFLOW.read_text(encoding="utf-8")


class TestTriggerDiscipline:
    def test_workflow_file_exists(self):
        assert WORKFLOW.is_file(), "missing .github/workflows/fedora-build.yml"

    def _triggers_block(self):
        lines = _workflow().splitlines()
        start = next(i for i, line in enumerate(lines) if line == "on:")
        end = next(
            i for i, line in enumerate(lines[start + 1:], start + 1)
            if line and not line.startswith((" ", "#"))
        )
        return "\n".join(lines[start:end])

    def test_triggers_push_main_tags_dispatch_only(self):
        triggers = self._triggers_block()
        assert "pull_request" not in triggers, "host workflow must never trigger on pull_request"
        # Prose and the guard job may name the event; only the trigger block is gated.
        assert "refs/heads/main" in triggers or "branches:[main]" in triggers.replace(" ", "")
        assert "'v*'" in triggers or '"v*"' in triggers
        assert "'rust-*'" in triggers or '"rust-*"' in triggers
        assert "workflow_dispatch" in triggers

    def test_fork_pr_guard_present(self):
        doc = _workflow()
        assert "fork" in doc, "host jobs need a fork-PR guard even though pull_request is not a trigger"
        assert "exit 1" in doc


class TestHostRunnerAndNoDeploy:
    def test_host_jobs_target_self_hosted_fedora(self):
        doc = _workflow()
        assert "self-hosted" in doc
        assert "fedora" in doc

    def test_never_activates_restarts_or_deploys(self):
        import re

        doc = _workflow()
        lowered = doc.lower()
        assert "systemctl" not in lowered, "staging only: no service restarts"
        assert "zgctl" not in lowered, "staging only: no zgctl run"
        assert not re.search(r"\bdeploy\b", lowered), "staging only: no go-live step"
        for line in doc.splitlines():
            if "activate-" in line:
                assert line.lstrip().startswith(("cp ", "#")), (
                    f"activation scripts may only be staged (cp), never run: {line!r}"
                )


class TestRustGatesMirrorShipRust:
    def test_fmt_clippy_test_gates(self):
        doc = _workflow()
        assert "cargo fmt --check" in doc
        assert "cargo clippy --all-targets" in doc
        assert "-D warnings" in doc
        assert "cargo test" in doc

    def test_ephemeral_parity_suite_never_prod(self):
        doc = _workflow()
        assert "parity" in doc
        # The parity suite raises its own throwaway cluster per run; the
        # workflow must not point it anywhere and must not shell anywhere.
        assert "DATABASE_URL" not in doc, "parity chooses its own ephemeral database"
        assert "5432" not in doc, "parity must not point at the database port"
        assert "5433" not in doc, "parity must not point at the database port"
        assert "\n          ssh " not in doc and "ssh \"" not in doc, (
            "build jobs never shell out: artifacts leave via upload-artifact only"
        )

    def test_static_musl_build_with_release_baked_in(self):
        doc = _workflow()
        assert "cargo zigbuild" in doc
        assert "x86_64-unknown-linux-musl" in doc
        assert "ZENITH_RELEASE" in doc

    def test_zero_build_warnings_gate(self):
        doc = _workflow()
        assert "check-build-warnings.sh" in doc


class TestFrontendStaging:
    def test_documented_install_and_tagged_outdir(self):
        doc = _workflow()
        assert "npm ci" in doc
        assert "npm run build" in doc
        assert "releases/" in doc

    def test_stages_where_activation_expects(self):
        doc = _workflow()
        assert "activate-frontend-release" in doc or "frontend/releases" in doc


class TestToolchainsAndStatus:
    def test_rust_toolchain_pinned(self):
        pin = (ROOT / "rust-toolchain.toml").read_text(encoding="utf-8")
        assert 'channel = "1.100.1"' in pin

    def test_node_version_pinned(self):
        pin = (ROOT / "frontend" / ".nvmrc").read_text(encoding="utf-8").strip()
        assert pin.startswith("22"), f"expected node 22 pin, got {pin!r}"

    def test_versions_recorded_in_run_output(self):
        doc = _workflow()
        for probe in ("rustc --version", "cargo --version", "node --version"):
            assert probe in doc, f"run output must record toolchain versions ({probe})"

    def test_posts_fedora_build_commit_status(self):
        doc = _workflow()
        assert "fedora-build" in doc
        assert "statuses" in doc or "createCommitStatus" in doc or "commit status" in doc.lower()


class TestNoSudoAndPinnedSupplyChain:
    def test_no_sudo_in_host_jobs(self):
        doc = _workflow()
        assert "sudo" not in doc, (
            "the runner user is unprivileged: build deps come from the box "
            "image (deployment/ci-runner), never from a sudo install at job time"
        )

    def test_all_actions_pinned_to_shas(self):
        import re

        doc = _workflow()
        uses = re.findall(r"(?m)^\s*uses:\s*(\S+)", doc)
        assert uses, "expected at least one uses: pin"
        for ref in uses:
            assert re.search(r"@[0-9a-f]{40}\b", ref), (
                f"action must be pinned to a commit SHA, not a floating tag: {ref}"
            )

    def test_zig_toolchain_pinned(self):
        doc = _workflow()
        assert "ziglang==" in doc, "ziglang pip install must pin a version"
        assert "--version" in doc and "cargo-zigbuild" in doc, (
            "cargo install cargo-zigbuild must pin a version"
        )
