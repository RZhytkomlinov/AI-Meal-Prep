"""
Azure SQL URL construction and token-based authentication.

Changes from the first version:
* No module-level settings load and no ``print`` of the URL. The old code
  printed the built URL on every call, which leaks the SQL password whenever
  Managed Identity is off.
* ``DefaultAzureCredential`` instead of ``ManagedIdentityCredential``, so the
  same code path works locally (``az login`` / VS Code) and in Azure (MI).
* The credential is created once per listener and its token is cached by the
  SDK; ``get_token`` is cheap on the hot path.
"""

from __future__ import annotations

import struct

from azure.identity import DefaultAzureCredential
from sqlalchemy.engine import URL

from config.settings import AzureSQLSettings

# ODBC attribute id for "access token", per the Microsoft ODBC driver docs.
SQL_COPT_SS_ACCESS_TOKEN = 1256
AZURE_SQL_SCOPE = "https://database.windows.net/.default"


def build_azure_sql_url(sql: AzureSQLSettings, *, use_sync: bool) -> URL:
    """Build a SQLAlchemy URL for Azure SQL.

    When ``sql.use_mi`` is set the ODBC string carries no credentials; a token
    is injected per connection by :class:`AzureSQLTokenListener`. Otherwise
    user/password are embedded.
    """
    if not sql.configured:
        raise RuntimeError("AZURE_SQL_SERVER and AZURE_SQL_DATABASE must be set")

    dialect = "pyodbc" if use_sync else sql.async_driver

    odbc_parts = [
        f"DRIVER={{{sql.driver}}}",
        f"SERVER={sql.server}",
        f"DATABASE={sql.database}",
        f"Encrypt={sql.encrypt}",
        f"TrustServerCertificate={sql.trust_server_cert}",
    ]

    if not sql.use_mi:
        if not (sql.user and sql.password):
            raise RuntimeError(
                "AZURE_SQL_USER and AZURE_SQL_PASSWORD are required when USE_DB_AUTH_MI is false"
            )
        odbc_parts += [f"UID={sql.user}", f"PWD={sql.password}"]

    return URL.create(
        drivername=f"mssql+{dialect}",
        query={"odbc_connect": ";".join(odbc_parts) + ";"},
    )


class AzureSQLTokenListener:
    """SQLAlchemy ``do_connect`` hook that attaches an Entra access token.

    Registered only when Managed Identity auth is enabled. Kept synchronous
    because ``do_connect`` is a sync event even on an async engine.
    """

    def __init__(self, client_id: str = "") -> None:
        # An empty client_id means "use whatever identity the environment
        # provides" (az login locally, system-assigned MI in Azure).
        self.credential = DefaultAzureCredential(managed_identity_client_id=client_id or None)

    def __call__(self, dialect, conn_rec, cargs, cparams) -> None:
        token = self.credential.get_token(AZURE_SQL_SCOPE).token
        token_bytes = token.encode("utf-16-le")
        token_struct = struct.pack(f"<I{len(token_bytes)}s", len(token_bytes), token_bytes)
        cparams.setdefault("attrs_before", {})[SQL_COPT_SS_ACCESS_TOKEN] = token_struct

    def close(self) -> None:
        self.credential.close()
