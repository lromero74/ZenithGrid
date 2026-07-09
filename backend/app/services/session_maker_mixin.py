"""Shared async-session-maker injection for class-based monitors/services.

Monitors that may run on a secondary event loop accept an injected async
session maker (one bound to that loop's engine) and fall back to the
application default when none is injected. This single source of truth
replaces the per-monitor ``set_session_maker`` / ``_get_sm`` copies.
"""


class BoundSessionMaker:
    """Adapt an existing AsyncSession into a ``session_maker()`` factory.

    Production monitors always use ``async_session_maker`` (fresh short-lived
    sessions). Callers that already hold a session (unit tests, rare legacy
    injectors) can pass it via ``check_all_*(db=...)``; this wrapper makes the
    scoped read/poll/write path work without a serial legacy fork.

    Sequential re-entry of the *same* session only — never open concurrent
    ``async with`` blocks on one BoundSessionMaker.
    """

    def __init__(self, session):
        self._session = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *_args):
        return False


class SessionMakerMixin:
    """Provides ``set_session_maker()`` / ``_get_sm()`` for monitor-style classes.

    The injected maker defaults to ``None`` via this class attribute, so
    subclasses don't need to initialise ``self._session_maker`` themselves.
    """

    _session_maker = None

    def set_session_maker(self, sm):
        """Inject a session maker (used when running on the secondary event loop)."""
        self._session_maker = sm

    def _get_sm(self):
        """Return the injected session maker, falling back to the default."""
        from app.database import async_session_maker
        return self._session_maker or async_session_maker
