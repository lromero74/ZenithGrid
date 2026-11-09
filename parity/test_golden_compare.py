"""golden_compare: float-tolerant JSON comparison for fixtures whose numbers come from libm/numpy.

The indicators and strategy_helpers fixtures are generated on a Mac and regenerated on the Linux CI
runner; some values differ in the last digit (97.56351733683988 vs ...87) because the math library
rounds differently. Structure, ints, strings and bools must still match exactly."""
import json

from golden_compare import first_json_mismatch


def mismatch(a, b, **kw):
    return first_json_mismatch(json.dumps(a).encode(), json.dumps(b).encode(), **kw)


def test_identical_documents_match():
    assert mismatch({"a": [1, 2.5, "x", True, None]}, {"a": [1, 2.5, "x", True, None]}) is None


def test_one_ulp_float_difference_matches():
    assert mismatch({"low": 97.56351733683988}, {"low": 97.56351733683987}) is None


def test_real_float_difference_is_reported_with_its_path():
    out = mismatch({"bars": [{"low": 97.5635}]}, {"bars": [{"low": 97.5636}]})
    assert out and "bars[0].low" in out


def test_int_vs_int_is_exact():
    assert mismatch({"n": 3}, {"n": 4}) is not None


def test_structure_and_type_differences_are_reported():
    assert mismatch({"a": 1}, {"b": 1}) is not None
    assert mismatch({"a": [1, 2]}, {"a": [1]}) is not None
    assert mismatch({"a": 1}, {"a": "1"}) is not None
    assert mismatch({"a": True}, {"a": 1}) is not None


def test_nan_matches_nan_and_inf_is_exact():
    assert mismatch({"a": float("nan")}, {"a": float("nan")}) is None
    assert mismatch({"a": float("inf")}, {"a": float("-inf")}) is not None


def test_tolerance_is_relative_and_tight():
    assert mismatch({"a": 1e6}, {"a": 1e6 + 1e-3}) is not None
