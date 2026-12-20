"""
Application Insights, finally wired to something.

``APPLICATIONINSIGHTS_CONNECTION_STRING`` has been in settings and in
`.env.example` since Phase 0, and Terraform has been creating the App Insights
resource since Phase 4's first half - but nothing read the value, so the
resource collected nothing. This module is the missing half.

``configure_azure_monitor`` is the distro, not the raw exporter: one call sets
up log, trace and metric export and auto-instruments FastAPI, httpx and the
Azure SDKs, so an HTTP request arrives in Application Insights as a span with
its log lines attached. That is also the groundwork for Phase 3 - whichever
tracer wins, Langfuse included, it speaks OpenTelemetry.

**It is a no-op without a connection string**, by design: tests, the eval CLI
and `docker compose` must not need an Azure resource, and a developer running
`uvicorn --reload` should not ship telemetry anywhere.
"""

from __future__ import annotations

import logging

from azure.identity import DefaultAzureCredential
from azure.monitor.opentelemetry import configure_azure_monitor

from config.settings import Settings
from observability.logger import APP_NAMESPACES, get_logger

logger = get_logger()

# The namespace the distro is pointed at. Everything else is given the same
# handler afterwards; see _share_exporter_with_other_namespaces.
PRIMARY_NAMESPACE = "app"


def _share_exporter_with_other_namespaces() -> int:
    """Put the exporter's handler on the other app namespaces too.

    ``configure_azure_monitor`` attaches its handler to one logger. Pointing it
    at the root logger instead would reach none of ours: ``configure_logging``
    sets ``propagate = False`` on each namespace, deliberately, so library
    records do not leak into the app's own handlers. So the handler is copied
    across rather than relying on propagation.
    """
    primary = logging.getLogger(PRIMARY_NAMESPACE)
    exporters = [
        handler
        for handler in primary.handlers
        if type(handler).__module__.startswith("opentelemetry")
    ]
    if not exporters:
        # The distro changed where it attaches its handler. Everything still
        # reaches stdout, and the platform still collects that.
        logger.warning(
            "Application Insights: no exporter handler found on %r; only its "
            "records will be exported",
            PRIMARY_NAMESPACE,
        )
        return 0

    shared = 0
    for namespace in APP_NAMESPACES:
        if namespace == PRIMARY_NAMESPACE:
            continue
        target = logging.getLogger(namespace)
        for handler in exporters:
            if handler not in target.handlers:
                target.addHandler(handler)
                shared += 1
    return shared


def configure_telemetry(settings: Settings) -> bool:
    """Export logs, traces and metrics to Application Insights.

    Returns whether it was switched on, so an entry point can say so in its
    startup line. Call it *after* ``configure_logging``, which creates the
    namespaces this attaches to.
    """
    connection_string = settings.applicationinsights_connection_string.strip()
    if not connection_string:
        logger.info("Application Insights: not configured, logging to stdout only")
        return False

    try:
        configure_azure_monitor(
            connection_string=connection_string,
            # Keyless, like every other service here. The connection string is
            # an *endpoint*, not a credential: its instrumentation key only
            # addresses the resource and cannot read telemetry back, so it is
            # not a secret in the sense a key or a SAS token is. Passing a
            # credential makes ingestion itself Entra-authenticated, which is
            # what lets `local_authentication_enabled = false` stand on the
            # resource.
            #
            # The synchronous credential is correct here, unusually: the
            # exporter sends from its own background thread, not from the
            # event loop, so an async credential would be the wrong shape and
            # there is nothing to block.
            credential=DefaultAzureCredential(),
            logger_name=PRIMARY_NAMESPACE,
        )
    except Exception:
        # Telemetry is not worth failing a deployment over: a bad connection
        # string, no managed identity, a blocked egress route or a transient
        # outage should cost observability, not availability.
        logger.exception("Application Insights: setup failed, continuing without it")
        return False

    _share_exporter_with_other_namespaces()
    logger.info("Application Insights: exporting logs, traces and metrics")
    return True
