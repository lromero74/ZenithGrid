"""Tests for scripts/check_bench_presence.py (run: cd backend && pytest tests/test_check_bench_presence.py -W error)."""
import importlib.util
import sys
from pathlib import Path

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


# Snapshot of origin/main at 6dc82d8b8: tags rust-0.9.0..rust-0.9.58 and their
# bench records. Fixed on purpose: live git tags move with every ship (rust-0.9.59
# broke a live-tag version of this test), and the live check is the script's main().
SNAPSHOT_GAPS = frozenset(
    f"rust-0.9.{n}"
    for n in (
        1, 2, 3, 4, 5, 6, 11, 18, 19, 20, 21, 22, 24, 25, 26, 28, 29, 31,
        35, 37, 38, 40, 41, 43, 45, 46, 47, 48, 49, 50, 54, 58,
    )
)


def test_grandfathered_list_is_exactly_the_snapshot_gaps():
    """Any edit to GRANDFATHERED must be a deliberate change to this snapshot too."""
    assert check_bench_presence.GRANDFATHERED == SNAPSHOT_GAPS
    assert len(SNAPSHOT_GAPS) == 32


def test_snapshot_gaps_are_the_only_problems_at_origin_main():
    tags = [f"rust-0.9.{n}" for n in range(0, 59)]
    benched = {t for t in tags if t not in SNAPSHOT_GAPS}
    assert check_bench_presence.problems(tags, benched, SNAPSHOT_GAPS) == []
