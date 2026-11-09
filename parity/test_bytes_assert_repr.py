"""A mismatched golden fixture must fail fast with a short report, not hang in pytest's difflib.

pytest runs EVERY pytest_assertrepr_compare implementation (it is not first-result), so a hook that
returns a short message does not stop the default quadratic diff. bytes_diff.install() replaces the
comparison pytest uses instead; these tests run a real failing assert in a subprocess to prove it."""
import subprocess
import sys
import textwrap
from pathlib import Path

import bytes_diff

PARITY_DIR = Path(__file__).resolve().parent

# Many similar lines that ALL differ: the shape that sends difflib's _fancy_replace into minutes.
FAILING_TEST = textwrap.dedent('''
    def test_big_mismatch():
        left = "\\n".join(f'  "key_{i}": {i}.00{i % 7}1234,' for i in range(40000)).encode()
        right = "\\n".join(f'  "key_{i}": {i}.00{i % 7}9999,' for i in range(40000)).encode()
        assert left == right, "golden is stale"
''')


def _run_inner(tmp_path, install):
    (tmp_path / "conftest.py").write_text(
        f"import sys\nsys.path.insert(0, {str(PARITY_DIR)!r})\nimport bytes_diff\n"
        + ("bytes_diff.install()\n" if install else ""))
    (tmp_path / "test_inner.py").write_text(FAILING_TEST)
    return subprocess.run([sys.executable, "-m", "pytest", "-vv", "-p", "no:cacheprovider", "test_inner.py"],
                          cwd=tmp_path, capture_output=True, text=True, timeout=60)


def test_installed_big_mismatch_fails_fast_with_a_short_report(tmp_path):
    result = _run_inner(tmp_path, install=True)
    assert result.returncode == 1
    assert "bytes differ" in result.stdout and "first difference at offset" in result.stdout
    assert "golden is stale" in result.stdout


def test_summary_reports_offset_and_lengths():
    out = bytes_diff.bytes_mismatch_summary(b"abcdef", b"abcXef")
    assert "6 vs 6 bytes" in out[0] and "offset 3" in out[0]


def test_summary_length_only_difference_points_at_the_end():
    assert "offset 3" in bytes_diff.bytes_mismatch_summary(b"abc", b"abcd")[0]


def test_other_comparisons_keep_pytests_normal_diff(tmp_path):
    (tmp_path / "conftest.py").write_text(
        f"import sys\nsys.path.insert(0, {str(PARITY_DIR)!r})\nimport bytes_diff\nbytes_diff.install()\n")
    (tmp_path / "test_inner.py").write_text("def test_x():\n    assert [1, 2, 3] == [1, 2, 4]\n")
    result = subprocess.run([sys.executable, "-m", "pytest", "-vv", "-p", "no:cacheprovider", "test_inner.py"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert result.returncode == 1 and "At index 2 diff" in result.stdout
