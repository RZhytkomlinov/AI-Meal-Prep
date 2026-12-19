"""
Per-request identifiers, carried in context variables.

A log line is only useful in Log Analytics if you can pull every line for one
request out of the pile. The request id is that key, and it has to reach the
formatter without being threaded through every function signature - hence
``ContextVar``, which is per-task and so safe under concurrent requests in a
way a module-level global is not.

Nothing here knows about HTTP. ``middleware/request_context.py`` sets these for
an API request; the ingestion worker sets them per queue message; the eval CLI
leaves them unset, and the formatter simply omits them.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar, Token

# "-" rather than "" so a JSON line always has the field and queries never have
# to special-case a missing key.
UNSET = "-"

request_id_var: ContextVar[str] = ContextVar("request_id", default=UNSET)
user_id_var: ContextVar[str] = ContextVar("user_id", default=UNSET)


def new_request_id() -> str:
    """A fresh id for a request that arrived without one."""
    return uuid.uuid4().hex


def set_request_context(*, request_id: str, user_id: str = UNSET) -> list[Token[str]]:
    """Bind the ids for the current task; returns tokens for ``reset``."""
    return [
        request_id_var.set(request_id or UNSET),
        user_id_var.set(user_id or UNSET),
    ]


def reset_request_context(tokens: list[Token[str]]) -> None:
    """Unbind, so a pooled worker task does not inherit the previous request."""
    for var, token in zip((request_id_var, user_id_var), tokens, strict=False):
        var.reset(token)


def current_request_id() -> str:
    return request_id_var.get()


def current_user_id() -> str:
    return user_id_var.get()
