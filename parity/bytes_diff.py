"""Short mismatch reports for bytes comparisons.

pytest (with -vv, which CI sets) explains a failed `bytes == bytes` assert with a difflib diff of the
whole blob; on a multi-megabyte golden fixture whose lines all differ that runs for hours. pytest calls
every `pytest_assertrepr_compare` implementation (it is not first-result), so a conftest hook cannot
stop the default one. install() wraps the comparison pytest itself uses so bytes get a one-screen report
and everything else keeps pytest's normal explanation."""
import inspect

from _pytest.assertion import util


def bytes_mismatch_summary(left: bytes, right: bytes) -> list[str]:
    first = next((i for i, (a, b) in enumerate(zip(left, right)) if a != b), min(len(left), len(right)))
    return [
        f"bytes differ: {len(left)} vs {len(right)} bytes, first difference at offset {first}",
        f"  left : ...{left[max(0, first - 40):first + 40]!r}",
        f"  right: ...{right[max(0, first - 40):first + 40]!r}",
    ]


def install() -> None:
    original = util.assertrepr_compare
    if getattr(original, "_bytes_diff_installed", False):
        return

    signature = inspect.signature(original)

    def assertrepr_compare(*args, **kwargs):
        # pytest passes these positionally in some versions and by keyword in others.
        bound = signature.bind(*args, **kwargs).arguments
        left, right = bound.get("left"), bound.get("right")
        if bound.get("op") == "==" and isinstance(left, bytes) and isinstance(right, bytes):
            return bytes_mismatch_summary(left, right)
        return original(*args, **kwargs)

    assertrepr_compare._bytes_diff_installed = True
    util.assertrepr_compare = assertrepr_compare
