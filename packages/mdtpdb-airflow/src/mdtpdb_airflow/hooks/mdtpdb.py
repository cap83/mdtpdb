"""Airflow hook for the MDTPDB Arrow Flight API."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from airflow.sdk import BaseHook
from mdtpdb_client import MdtpFlightClient


class MdtpdbFlightHook(BaseHook):
    """Connect to MDTPDB over Arrow Flight.

    The Airflow connection stores the Flight endpoint in ``host``/``port``,
    credentials in ``login``/``password``, and the default database in
    ``schema``. Optional JSON extra fields:

    - ``schema``: target schema inside the database (default ``public``);
    - ``database``: override the database selected from ``conn.schema``;
    - ``tls``: use ``grpc+tls`` instead of ``grpc``;
    - ``tls_root_certs``: path to a PEM CA bundle;
    - ``port``: fallback Flight port when ``conn.port`` is empty.
    """

    conn_name_attr = "mdtpdb_conn_id"
    default_conn_name = "mdtpdb_default"
    conn_type = "mdtpdb"
    hook_name = "MDTPDB Flight"

    def __init__(self, mdtpdb_conn_id: str = default_conn_name) -> None:
        super().__init__()
        self.mdtpdb_conn_id = mdtpdb_conn_id

    @classmethod
    def get_connection_form_widgets(cls) -> dict[str, Any]:
        # Standard connection fields are enough; optional Flight/TLS settings
        # live in the connection's Extra JSON.
        return {}

    @classmethod
    def get_ui_field_behaviour(cls) -> dict[str, Any]:
        return {
            "hidden_fields": [],
            "relabeling": {
                "host": "Flight host",
                "port": "Flight port",
                "schema": "Database",
                "login": "User",
                "password": "Password",
            },
            "placeholders": {
                "host": "127.0.0.1",
                "port": "8815",
                "schema": "main",
            },
        }

    @staticmethod
    def _as_bool(value: Any, default: bool = False) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)

    @contextmanager
    def get_client(
        self,
        *,
        database: str | None = None,
        schema: str | None = None,
    ) -> Iterator[MdtpFlightClient]:
        """Yield a logged-in ``MdtpFlightClient`` and close it on exit."""
        connection = self.get_connection(self.mdtpdb_conn_id)
        extra = connection.extra_dejson or {}

        host = connection.host or "127.0.0.1"
        port = int(connection.port or extra.get("port") or 8815)
        use_tls = self._as_bool(extra.get("tls"), default=False)
        uri = f"{'grpc+tls' if use_tls else 'grpc'}://{host}:{port}"

        tls_root_certs = None
        cert_path = extra.get("tls_root_certs")
        if cert_path:
            tls_root_certs = Path(str(cert_path)).read_bytes()

        target_database = (
            database
            or extra.get("database")
            or connection.schema
            or "main"
        )
        target_schema = schema or extra.get("schema") or "public"

        client = MdtpFlightClient(uri, tls_root_certs=tls_root_certs)
        try:
            client.login(
                user=connection.login or "admin",
                password=connection.password or "",
                database=target_database,
                schema=target_schema,
            )
            yield client
        finally:
            client.close()

    def test_connection(self) -> tuple[bool, str]:
        try:
            with self.get_client() as client:
                client.query("select 1")
        except Exception as exc:  # pragma: no cover - depends on server
            return False, str(exc)
        return True, "Connection successfully tested"
