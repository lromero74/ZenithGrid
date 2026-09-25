"""Every pagination offset/skip query parameter must reject negatives with 422.

An unbounded `offset: int = 0` let `?offset=-1` reach PostgreSQL, which
rejects a negative OFFSET -> 500 (found by the Rust parity suite on
GET /api/bots/{id}/logs, 2026-09-25). Most routes already declare
`Query(0, ge=0)`; this guard keeps every route consistent.
"""

from annotated_types import Ge
from fastapi.routing import APIRoute

from app.main import app

PAGINATION_PARAMS = {"offset", "skip"}


def _lower_bound(field) -> int | None:
    for meta in field.field_info.metadata:
        if isinstance(meta, Ge):
            return meta.ge
    return None


def test_every_offset_param_is_non_negative():
    unbounded = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for field in route.dependant.query_params:
            if field.name in PAGINATION_PARAMS:
                ge = _lower_bound(field)
                if ge is None or ge < 0:
                    unbounded.append(f"{sorted(route.methods)} {route.path} ?{field.name}")
    assert not unbounded, f"unbounded pagination params: {unbounded}"
