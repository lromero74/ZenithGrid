"""Hard cap on tool output so one call can never flood the model's context."""

from __future__ import annotations

import json
from typing import Any

_STRING_LIMITS = (2_000, 500, 120)
MAX_NOTES = 6


def _size(value: Any) -> int:
    # Measured pretty-printed: that is the worst case a client may render.
    return len(json.dumps(value, indent=2, default=str))


def _cap_lists(value: Any, limit: int, path: str, notes: list[str]) -> Any:
    if isinstance(value, dict):
        return {k: _cap_lists(v, limit, f"{path}.{k}" if path else str(k), notes) for k, v in value.items()}
    if isinstance(value, list):
        if len(value) > limit:
            head = (limit + 1) // 2
            tail = limit // 2
            omitted = len(value) - head - tail
            label = path or "result"
            notes.append(
                f"{label}: {omitted} of {len(value)} items omitted from the middle "
                f"(kept the first {head} and last {tail}); narrow the query (limit/offset/account) for the rest."
            )
            value = value[:head] + (value[-tail:] if tail else [])
        return [_cap_lists(v, limit, f"{path}[]" if path else "[]", notes) for v in value]
    return value


def _cap_strings(value: Any, limit: int, counter: list[int]) -> Any:
    if isinstance(value, dict):
        return {k: _cap_strings(v, limit, counter) for k, v in value.items()}
    if isinstance(value, list):
        return [_cap_strings(v, limit, counter) for v in value]
    if isinstance(value, str) and len(value) > limit:
        counter[0] += 1
        return value[:limit] + "...[truncated]"
    return value


def _limit_notes(notes: list[str]) -> list[str]:
    """Keep the envelope small even when hundreds of nested lists were shortened (text-truncation notes always stay)."""
    important = [n for n in notes if "truncated" in n]
    rest = [n for n in notes if "truncated" not in n]
    if len(rest) > MAX_NOTES:
        rest = rest[:MAX_NOTES] + [f"...and {len(rest) - MAX_NOTES} more lists were shortened."]
    return rest + important


def cap_output(data: Any, *, max_chars: int, max_items: int) -> tuple[Any, list[str]]:
    """Return (possibly shortened copy of data, notes explaining every cut). Data never exceeds max_chars."""
    capped, notes = _cap_output(data, max_chars=max_chars, max_items=max_items)
    return capped, _limit_notes(notes)


def _cap_output(data: Any, *, max_chars: int, max_items: int) -> tuple[Any, list[str]]:
    limit = max(1, max_items)
    notes: list[str] = []
    capped = _cap_lists(data, limit, "", notes)
    if _size(capped) <= max_chars:
        return capped, notes

    while _size(capped) > max_chars and limit > 1:
        limit = max(1, limit // 2)
        notes = []
        capped = _cap_lists(data, limit, "", notes)
    if _size(capped) <= max_chars:
        return capped, notes

    for string_limit in _STRING_LIMITS:
        counter = [0]
        shortened = _cap_strings(capped, string_limit, counter)
        if counter[0]:
            notes.append(f"{counter[0]} long text value(s) truncated to {string_limit} characters.")
        capped = shortened
        if _size(capped) <= max_chars:
            return capped, notes

    text = json.dumps(capped, default=str)
    keep = max(0, max_chars - 200)
    result = {"truncated_json": text[:keep]}
    while keep > 0 and _size(result) > max_chars:  # JSON escaping can inflate the text; shrink until it fits
        keep = int(keep * 0.8)
        result = {"truncated_json": text[:keep]}
    notes.append("Result was far too large; only the start of its JSON text is shown (truncated).")
    return result, notes
