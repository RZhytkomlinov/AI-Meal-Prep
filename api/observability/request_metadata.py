"""
Request metadata: which request this is, and who is asking.

Three parts share these names, and it is worth knowing which does what:

* **this module holds** the values, in ``ContextVar`` - per-task, so it is safe
  under concurrent requests in a way a module-level global is not;
* ``RequestMetadataMiddleware`` **sets** them, once per HTTP request;
* ``RequestMetadataFilter`` in ``observability/logger.py`` **injects** them into every
  log record, which is the point of the whole arrangement.

A log line is only useful in a log store if you can pull every line for one
request out of the pile, and the metadata has to reach the formatter without
being threaded through every function signature in between.

Nothing here knows about HTTP, deliberately: the ingestion worker sets the same
values per queue message, and the eval CLI leaves them unset, where the
formatter simply omits them.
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


def set_request_metadata(*, request_id: str, user_id: str = UNSET) -> list[Token[str]]:
    """Bind the ids for the current task; returns tokens for ``reset``."""
    return [
        request_id_var.set(request_id or UNSET),
        user_id_var.set(user_id or UNSET),
    ]


def reset_request_metadata(tokens: list[Token[str]]) -> None:
    """Unbind, so a pooled worker task does not inherit the previous request."""
    for var, token in zip((request_id_var, user_id_var), tokens, strict=False):
        var.reset(token)


def current_request_id() -> str:
    return request_id_var.get()


def current_user_id() -> str:
    return user_id_var.get()
