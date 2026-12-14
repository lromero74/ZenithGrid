"""Hard cap on tool output size."""

from __future__ import annotations

import json

from zenithgrid_mcp.output import cap_output


def _size(value) -> int:
    return len(json.dumps(value))


def test_small_payload_is_untouched():
    data = {"a": [1, 2, 3], "b": "text"}
    capped, notes = cap_output(data, max_chars=10_000, max_items=100)
    assert capped == data
    assert notes == []


def test_long_list_keeps_head_and_tail_and_says_so():
    data = list(range(1000))
    capped, notes = cap_output(data, max_chars=100_000, max_items=10)
    assert len(capped) <= 10
    assert capped[0] == 0 and capped[-1] == 999  # both ends kept (newest could be at either end)
    assert any("990" in n and "omitted" in n for n in notes)


def test_nested_lists_are_capped_too():
    data = {"rows": [{"id": i, "legs": list(range(500))} for i in range(300)]}
    capped, notes = cap_output(data, max_chars=1_000_000, max_items=20)
    assert len(capped["rows"]) <= 20
    assert all(len(row["legs"]) <= 20 for row in capped["rows"])
    assert notes


def test_serialized_size_is_hard_capped_even_when_items_are_huge():
    data = [{"id": i, "blob": "x" * 5_000} for i in range(50)]
    capped, notes = cap_output(data, max_chars=20_000, max_items=100)
    assert _size(capped) <= 20_000
    assert notes


def test_single_enormous_string_is_truncated():
    capped, notes = cap_output({"html": "y" * 500_000}, max_chars=10_000, max_items=100)
    assert _size(capped) <= 10_000
    assert any("truncated" in n for n in notes)


def test_result_stays_valid_json_data():
    capped, _ = cap_output({"rows": [{"n": i} for i in range(1000)]}, max_chars=2_000, max_items=100)
    json.dumps(capped)  # must not raise


def test_degenerate_limits_still_return_something_small():
    capped, notes = cap_output({"rows": list(range(100))}, max_chars=200, max_items=100)
    assert _size(capped) <= 200
    assert notes


def test_unshrinkable_wide_objects_fall_back_to_a_cut_json_text_that_still_fits():
    wide = {f"key_{i}": "value" for i in range(5_000)}
    capped, notes = cap_output(wide, max_chars=2_000, max_items=100)
    assert _size(capped) <= 2_000
    assert "truncated_json" in capped
    assert any("truncated" in n for n in notes)


def test_hundreds_of_shortened_nested_lists_yield_a_few_notes_only():
    data = {"rows": [{"legs": list(range(50))} for _ in range(40)]}
    _, notes = cap_output(data, max_chars=1_000_000, max_items=20)
    assert 1 < len(notes) <= 8
    assert any("more lists were shortened" in n for n in notes)
