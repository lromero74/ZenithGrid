"""Tests for scripts/check_bench_presence.py (run: cd backend && pytest tests/test_check_bench_presence.py -W error)."""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load():
    path = ROOT / "scripts" / "check_bench_presence.py"
    spec = importlib.util.spec_from_file_location("_check_bench_presence", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check_bench_presence = _load()


def test_shipped_tags_parse_only_release_tags_and_sort_numerically():
    out = "rust-0.9.10\nrust-0.9.2\nv3.64.16\nrust-0.9.2-rc1\nrust-0.10.0\n"
    assert check_bench_presence.shipped_tags(out) == ["rust-0.9.2", "rust-0.9.10", "rust-0.10.0"]


def test_a_new_tag_without_a_bench_record_is_a_problem():
    problems = check_bench_presence.problems(["rust-0.9.59"], benched=set(), grandfathered=set())
    assert problems == ["rust-0.9.59: shipped with no docs/rust_perf record"]


def test_a_tag_with_a_bench_record_is_clean():
    assert check_bench_presence.problems(["rust-0.9.59"], {"rust-0.9.59"}, set()) == []


def test_a_grandfathered_gap_is_allowed():
    assert check_bench_presence.problems(["rust-0.9.28"], set(), {"rust-0.9.28"}) == []


def test_a_grandfathered_entry_that_now_has_a_record_must_be_removed_from_the_list():
    problems = check_bench_presence.problems(["rust-0.9.28"], {"rust-0.9.28"}, {"rust-0.9.28"})
    assert problems == ["rust-0.9.28: grandfathered but a bench record now exists; remove it from GRANDFATHERED"]


def test_a_grandfathered_name_that_is_not_a_shipped_tag_is_a_problem():
    problems = check_bench_presence.problems([], set(), {"rust-0.9.999"})
    assert problems == ["rust-0.9.999: grandfathered but not a shipped tag; remove it from GRANDFATHERED"]


def test_grandfathered_list_is_exactly_the_real_repo_gaps():
    """The list must match origin/main reality: no unlisted gap, no stale entry."""
    tags = check_bench_presence.shipped_tags(
        subprocess.run(["git", "tag", "-l", "rust-0.9.*"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    )
    benched = check_bench_presence.bench_names(ROOT)
    assert check_bench_presence.problems(tags, benched, check_bench_presence.GRANDFATHERED) == []
