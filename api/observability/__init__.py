"""
Logging, telemetry and request metadata.

Split out of ``config/`` because they are not configuration. ``config/`` is
process wiring that is read once and handed to something - settings, the
SQLAlchemy engine, the Azure clients. These three are *runtime*: they hold a
per-request value, decide the shape of a line, and ship both somewhere. They
also only make sense together, which is the real argument - the request id is
the join key between a log line, an Application Insights trace and, once Phase
3 picks a tracer, a span.

Modules are imported by path (``from observability.logger import get_logger``)
rather than re-exported here, which is how the rest of this codebase reads.
"""
