"""Session-scoped target routing.

The router sits between the tools and the :class:`TargetClientPool`. Every
request carries a *transport-stable* session key (set by
:class:`TargetRoutingMiddleware` into a :class:`contextvars.ContextVar`), and
the router resolves that session's selected target — falling back to the
registry default when the session has not made a selection.

FastMCP's ``Context.session_id`` is **not** stable across requests (it changes
per request on the HTTP transports), so the key is derived from the transport
instead: the ``mcp-session-id`` header for HTTP, a single constant for stdio
(one client per process), and a default key when no context exists. See
:func:`derive_session_key`.

Tools are written against a :class:`ComfyUIClient` and never change:
``TargetRouter.__getattr__`` forwards attribute access to the client for the
currently-bound session, so the router can be passed anywhere a client is
expected.

Concurrency safety comes from the context variable, not shared mutable state:
each request runs in its own context (asyncio task), so a selection bound for
one session is never visible to another.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from fastmcp.server.dependencies import get_http_headers

from comfyui_mcp.client import ComfyUIClient, TargetClientPool
from comfyui_mcp.targets import TargetConfig, TargetRegistry

_BOUND_SESSION: ContextVar[str | None] = ContextVar("comfyui_target_session", default=None)

# Keys for transports that carry no per-session identifier. stdio serves a
# single client per process, so every request shares one selection; a call
# with no FastMCP context at all gets its own default bucket.
STDIO_SESSION_KEY = "stdio"
DEFAULT_SESSION_KEY = "default"

# The Streamable HTTP transport identifies a session with this header, not with
# ``Context.session_id`` (which FastMCP regenerates per request).
_MCP_SESSION_HEADER = "mcp-session-id"


def _http_session_id() -> str | None:
    """The ``mcp-session-id`` header for the current request, if any."""
    try:
        headers = get_http_headers(include={_MCP_SESSION_HEADER})
    except Exception:
        # No live HTTP request (stdio, direct unit-test call, background task).
        return None
    value = headers.get(_MCP_SESSION_HEADER)
    return value or None


def derive_session_key(context: object | None = None) -> str:
    """Return a transport-stable key for the calling session.

    * HTTP — ``http:<mcp-session-id>`` from the request header.
    * stdio — :data:`STDIO_SESSION_KEY` (one client per process).
    * no context — :data:`DEFAULT_SESSION_KEY`.

    Deliberately ignores ``Context.session_id``: it is request-scoped on the
    HTTP transports, so keying a persistent selection map by it would lose the
    selection between calls. ``context`` is only used to tell a live MCP
    request (stdio) from no context at all.
    """
    http_session_id = _http_session_id()
    if http_session_id:
        return f"http:{http_session_id}"
    if context is not None:
        return STDIO_SESSION_KEY
    return DEFAULT_SESSION_KEY


class UnknownTargetError(ValueError):
    """Raised when a session selects a name the registry does not know.

    Carries the valid names and the session's previous selection so callers can
    return a structured error and leave the previous selection untouched.
    """

    def __init__(
        self,
        name: str,
        valid_names: list[str],
        previous: str | None = None,
    ) -> None:
        self.name = name
        self.valid_names = list(valid_names)
        self.previous = previous
        super().__init__(f"unknown target {name!r}; available targets: {sorted(self.valid_names)}")

    def as_dict(self) -> dict[str, Any]:
        """Structured error payload for tool results."""
        return {
            "ok": False,
            "error": "unknown_target",
            "message": str(self),
            "target": self.name,
            "valid_targets": sorted(self.valid_names),
            "selected": self.previous,
        }


class TargetRouter:
    """Resolve per-session target selections to pooled clients.

    ``registry`` validates names and supplies the default; ``pool`` owns the
    lazily-created clients. When no pool is supplied, one is built from the
    registry.
    """

    def __init__(
        self,
        registry: TargetRegistry | None = None,
        *,
        pool: TargetClientPool | None = None,
    ) -> None:
        if pool is not None:
            registry = pool.registry if registry is None else registry
        if registry is None:
            raise ValueError("TargetRouter requires a registry or a client pool")
        self._registry = registry
        self._pool = pool if pool is not None else TargetClientPool(registry)
        self._selections: dict[str, str] = {}

    # -- registry surface -------------------------------------------------
    @property
    def registry(self) -> TargetRegistry:
        return self._registry

    @property
    def pool(self) -> TargetClientPool:
        return self._pool

    @property
    def default_name(self) -> str:
        return self._registry.default_name

    def names(self) -> list[str]:
        """Configured target names in registry order."""
        return self._registry.names()

    def current_name(self, session_id: str | None) -> str:
        """The target a session currently uses (its selection or the default)."""
        if session_id is not None:
            selected = self._selections.get(session_id)
            if selected is not None:
                return selected
        return self._registry.default_name

    def select(self, session_id: str | None, name: str) -> TargetConfig:
        """Select ``name`` for ``session_id`` after validating it.

        Raises :class:`UnknownTargetError` without mutating the session's
        previous selection when the name is not configured.
        """
        target = self._registry.get(name)
        if target is None:
            raise UnknownTargetError(
                name,
                self._registry.names(),
                self._selections.get(session_id) if session_id is not None else None,
            )
        if session_id is not None:
            self._selections[session_id] = name
        return target

    def clear(self, session_id: str) -> None:
        """Forget a session's selection (it falls back to the default)."""
        self._selections.pop(session_id, None)

    # -- request-scoped binding ------------------------------------------
    @property
    def bound_session_id(self) -> str | None:
        """The session bound to the current request context, if any."""
        return _BOUND_SESSION.get()

    @contextmanager
    def bind(self, session_id: str | None) -> Iterator[TargetRouter]:
        """Bind ``session_id`` for the duration of the ``with`` block."""
        token = _BOUND_SESSION.set(session_id)
        try:
            yield self
        finally:
            _BOUND_SESSION.reset(token)

    # -- client resolution ------------------------------------------------
    def client_for(self, session_id: str | None = None) -> ComfyUIClient:
        """The pooled client for ``session_id`` (default when unknown/None)."""
        if session_id is None:
            session_id = _BOUND_SESSION.get()
        return self._pool.get(self.current_name(session_id))

    def _resolve_client(self) -> ComfyUIClient:
        return self._pool.get(self.current_name(_BOUND_SESSION.get()))

    def __getattr__(self, name: str) -> Any:
        # Private attributes must not trigger client resolution; this also
        # keeps ``__getattr__`` from recursing during initialisation.
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._resolve_client(), name)
