# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL listener on top of riffq."""

from __future__ import annotations

import os
import socket
import threading

import riffq

from mdtpdb.runtime.logger import log
from mdtpdb.protocols.postgres.catalog_source import _PgCatalogSource
from mdtpdb.protocols.postgres.connection import MdtpPostgresConnection
from mdtpdb.protocols.postgres.proxy import PgProxy


def _free_loopback_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
    finally:
        probe.close()

class MdtpPostgresServer:
    """PG listener on top of riffq."""

    def __init__(self, server, host: str, port: int) -> None:
        self.server = server
        self.address = f"{host}:{port}"
        self._proxy = None
        self._serve_thread = None

        connection_cls = type(
            "BoundMdtpPostgresConnection",
            (MdtpPostgresConnection,),
            {"server": server},
        )

        backend_port = _free_loopback_port()
        backend_address = f"127.0.0.1:{backend_port}"
        self._server = riffq.RiffqServer(backend_address, connection_cls)
        connection_cls.riffq_server = self._server
        on_client = getattr(server, "register_pg_client", None)
        on_client_closed = getattr(server, "unregister_pg_client", None)
        if server.config.tls.enabled:
            self._proxy = PgProxy(
                host,
                port,
                "127.0.0.1",
                backend_port,
                server.config.tls.cert_file,
                server.config.tls.key_file,
                on_cancel=self._cancel_by_peer,
                on_client=on_client,
                on_client_closed=on_client_closed,
            )
        else:
            self._proxy = PgProxy(
                host,
                port,
                "127.0.0.1",
                backend_port,
                on_cancel=self._cancel_by_peer,
                on_client=on_client,
                on_client_closed=on_client_closed,
            )

        # psql/BI clients read pg_catalog and information_schema, we serve them
        # from the live catalog rather than from the session DuckDB.
        self._server.set_lazy_catalog(_PgCatalogSource(server))

        # The forked riffq sends non-catalog user SQL straight to the host,
        # bypassing DataFusion parser/planner limitations (CTE joins, ASOF,
        # trailing comments, ...). Docker already enables it; default it on
        # for local/Windows starts too. Set MDTPDB_RIFFQ_PASSTHROUGH=0 to opt
        # out. The official wheel has no setter, so warn and continue.
        raw_passthrough = os.environ.get("MDTPDB_RIFFQ_PASSTHROUGH", "1")
        if raw_passthrough.lower() not in {"0", "false", "no", "off"}:
            setter = getattr(self._server, "set_query_passthrough", None)
            if setter is None:
                log.warning(
                    "pg: MDTPDB_RIFFQ_PASSTHROUGH is set but riffq has no "
                    "passthrough support"
                )
            else:
                setter(True)
                log.info("pg: riffq query passthrough enabled")

    def _cancel_by_peer(self, ip: str, port: int) -> bool:
        resolver = getattr(self.server, "cancel_pg_connection", None)
        if resolver is None:
            return False
        return bool(resolver(ip, port))

    def _serve_backend(self) -> None:
        try:
            self._server.start(tls=False, catalog_emulation=True)
        except Exception:
            log.exception("pg: backend listener stopped unexpectedly")

    def serve(self) -> None:
        mode = "TLS-only " if self.server.config.tls.enabled else ""
        log.info("pg: %slistener on %s", mode, self.address)
        self._serve_thread = threading.Thread(
            target=self._serve_backend,
            name="mdtpdb-pg-backend",
            daemon=True,
        )
        self._serve_thread.start()
        self._proxy.serve_forever()

    def stop(self) -> None:
        if self._proxy is not None:
            self._proxy.stop()
