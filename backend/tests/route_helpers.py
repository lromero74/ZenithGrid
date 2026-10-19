"""Route-inspection helper for tests.

FastAPI >= 0.146 includes routers lazily: ``app.routes`` holds opaque
``_IncludedRouter`` entries instead of a flat list of ``APIRoute``.
``fastapi.routing.iter_route_contexts`` is the supported flattener.
"""

from typing import Iterator

from fastapi.routing import APIRoute, RouteContext, iter_route_contexts


def iter_route_ctx(application) -> Iterator[RouteContext]:
    """Every effective route (flattened across included routers)."""
    yield from iter_route_contexts(application.routes)


def iter_api_routes(application) -> Iterator[RouteContext]:
    """Effective HTTP API routes; each proxies path/methods/dependant/endpoint."""
    for ctx in iter_route_ctx(application):
        if isinstance(ctx.original_route, APIRoute):
            yield ctx
