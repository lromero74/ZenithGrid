"""Middleware test-area conftest.

Eagerly imports ``fastapi.testclient`` under a narrowly scoped suppression.
starlette 1.x's ``testclient`` module emits third-party, import-time warnings
we cannot fix in-repo — the deprecated ``anyio.abc.BlockingPortal`` alias
(anyio) and the ``httpx``-vs-``httpx2`` notice (starlette) — and a CLI
``-W error`` overrides the ``filterwarnings`` ignore in ``backend/pytest.ini``,
turning them into collection errors. Importing once here (``sys.modules``
serves every later ``from fastapi.testclient import ...``) means the warnings
never fire during collection or test runs.
"""

import importlib
import warnings

_THIRDPARTY_TESTCLIENT_WARNINGS = (
    (r"The anyio\.abc\.BlockingPortal alias is deprecated", DeprecationWarning),
    (r"Using `httpx` with `starlette\.testclient` is deprecated", UserWarning),
)

with warnings.catch_warnings():
    for _message, _category in _THIRDPARTY_TESTCLIENT_WARNINGS:
        warnings.filterwarnings("ignore", message=_message, category=_category)
    importlib.import_module("fastapi.testclient")
