"""Regression: importing the TestClient surface used by the middleware tests must
not emit any warning.

starlette 1.6's ``testclient`` module touches the deprecated
``anyio.abc.BlockingPortal`` alias at import time, and without ``httpx2``
installed it additionally warns that ``httpx`` use is deprecated. Under
``pytest -W error`` either warning becomes a collection error for every
middleware test module importing ``fastapi.testclient``. This test mirrors
``-W error`` in-process so the failure shows up as a red test, not just a
collection error.
"""

import warnings


def test_testclient_import_emits_no_warnings():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        import fastapi.testclient  # noqa: F401
