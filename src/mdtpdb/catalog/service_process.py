"""Catalog/transaction service process.

The child owns the DuckDB catalog connection and the in-memory catalog graph.
Every mutation still happens inside the catalog service; the coordinator and
data workers receive a read-only replica or explicit RPC results.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import time
from pathlib import Path

import duckdb
import zmq

from mdtpdb.catalog.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.errors import CatalogError
from mdtpdb.catalog.metadata import DEFAULT_SCHEMA
from mdtpdb.catalog.move_journal import CatalogMoveJournal
from mdtpdb.catalog.protocol import encode_request
from mdtpdb.catalog.rpc import CatalogRpcServer
from mdtpdb.catalog.service import CatalogService
from mdtpdb.catalog.template import (
    CATALOG_SCHEMA_VERSION,
    ensure_meta_table,
    prepare_catalog,
    read_schema_version,
)
from mdtpdb.core.errors import StartupError
from mdtpdb.core.logger import log
from mdtpdb.core.paths import ensure_writable_dir
from mdtpdb.core.process_watchdog import start_parent_watchdog
from mdtpdb.storage.s3 import configure_duckdb_s3


def _open_catalog(config):
    metadata_path = Path(config.metadata_db)
    ensure_writable_dir(
        metadata_path.parent or Path("."),
        "metadata database directory",
    )

    if prepare_catalog(config.metadata_db, config.metadata_template):
        log.info(
            "catalog: created '%s' from template '%s'",
            config.metadata_db,
            config.metadata_template,
        )
    elif not metadata_path.exists():
        log.warning(
            "catalog: template '%s' not found, creating empty catalog at '%s'",
            config.metadata_template,
            config.metadata_db,
        )

    deadline = time.monotonic() + 20.0
    while True:
        try:
            connection = duckdb.connect(config.metadata_db)
            break
        except Exception as exc:
            message = str(exc).lower()
            lock_like = any(
                token in message
                for token in (
                    "being used by another process",
                    "could not set lock",
                    "conflicting lock",
                    "cannot open file",
                )
            )
            if lock_like and time.monotonic() < deadline:
                # A previous server may still be releasing the catalog during
                # a fast restart. The old catalog process has a parent-death
                # watchdog; wait for its timeout instead of failing startup.
                time.sleep(0.2)
                continue
            raise StartupError(
                f"Cannot open metadata database '{config.metadata_db}': {exc}"
            ) from exc

    try:
        if config.s3.enabled:
            configure_duckdb_s3(connection, config.s3, install=True)
        version = read_schema_version(connection)
        if version > CATALOG_SCHEMA_VERSION:
            raise StartupError(
                f"Catalog schema version {version} is newer than supported "
                f"{CATALOG_SCHEMA_VERSION}: upgrade mdtpdb"
            )
        created, altered = DuckDBMetadataRepository.ensure_catalog_db(connection)
        ensure_meta_table(connection)
        if created:
            log.info("catalog: created tables %s", ", ".join(created))
        if altered:
            log.info("catalog: added columns %s", ", ".join(altered))
        repository = DuckDBMetadataRepository(connection)
        try:
            recovered = CatalogMoveJournal(repository).recover_pending()
        except CatalogError as exc:
            raise StartupError(
                f"Cannot recover catalog moves: {exc}"
            ) from exc
        if recovered:
            log.info("catalog: recovered %d move intent(s)", len(recovered))
        repository.load()
    except Exception:
        connection.close()
        raise

    service = CatalogService(
        repository,
        lambda: None,
        default_database=config.default_db_name,
        default_schema=DEFAULT_SCHEMA,
    )
    return connection, service


def _service_main(ready_queue, config) -> None:
    start_parent_watchdog()
    connection = None
    server = None
    try:
        connection, service = _open_catalog(config)
        server = CatalogRpcServer(service)
        ready_queue.put(("ok", server.endpoint))
        server.serve_forever()
    except Exception as exc:
        try:
            ready_queue.put(("error", str(exc)))
        except Exception:
            pass
        log.exception("catalog service process failed")
    finally:
        if server is not None:
            server.close()
        if connection is not None:
            connection.close()


class CatalogServiceProcess:
    """Parent-side handle for the catalog service child process."""

    def __init__(self, config, startup_timeout: float = 30.0) -> None:
        self._context = mp.get_context("spawn")
        self._ready = self._context.Queue()
        self._process = self._context.Process(
            target=_service_main,
            args=(self._ready, config),
            name="mdtpdb-catalog",
            daemon=True,
        )
        self._process.start()
        try:
            status, value = self._ready.get(timeout=startup_timeout)
        except Exception as exc:
            self._process.terminate()
            raise StartupError("Catalog service did not start") from exc
        if status != "ok":
            self._process.join(timeout=5)
            raise StartupError(f"Cannot start catalog service: {value}")
        self.endpoint = value
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        context = zmq.Context()
        socket = context.socket(zmq.REQ)
        socket.setsockopt(zmq.LINGER, 0)
        socket.setsockopt(zmq.RCVTIMEO, 10_000)
        socket.setsockopt(zmq.SNDTIMEO, 10_000)
        socket.connect(self.endpoint)
        try:
            request = encode_request("catalog_stop", {})
            socket.send(json.dumps(request).encode("utf-8"))
            socket.recv()
        except Exception:
            pass
        try:
            socket.close(linger=0)
        except Exception:
            pass
        try:
            context.term()
        except Exception:
            pass
        self._process.join(timeout=10)
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(timeout=5)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
