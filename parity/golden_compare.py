"""Float-tolerant comparison of two JSON documents (see test_golden_compare.py for why)."""
import json
import math

REL_TOL = 1e-12  # about 4500 ULPs: far tighter than any real change, far looser than libm rounding


def first_json_mismatch(left: bytes, right: bytes, rel_tol: float = REL_TOL) -> str | None:
    """Return a description of the first difference between two JSON documents, or None if they
    match: floats within rel_tol (NaN == NaN), everything else exactly (bool is not int)."""
    return _walk(json.loads(left), json.loads(right), "$", rel_tol)


def _walk(a, b, path: str, rel_tol: float) -> str | None:
    if isinstance(a, bool) or isinstance(b, bool):
        return None if (type(a) is type(b) and a == b) else f"{path}: {a!r} != {b!r}"
    if isinstance(a, float) and isinstance(b, float):
        if math.isnan(a) and math.isnan(b):
            return None
        return None if math.isclose(a, b, rel_tol=rel_tol, abs_tol=0.0) else f"{path}: {a!r} != {b!r}"
    if isinstance(a, dict) and isinstance(b, dict):
        if a.keys() != b.keys():
            return f"{path}: keys differ ({sorted(a.keys() ^ b.keys())[:5]})"
        for key in a:
            found = _walk(a[key], b[key], f"{path}.{key}", rel_tol)
            if found:
                return found
        return None
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return f"{path}: length {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            found = _walk(x, y, f"{path}[{i}]", rel_tol)
            if found:
                return found
        return None
    return None if (type(a) is type(b) and a == b) else f"{path}: {a!r} != {b!r}"
