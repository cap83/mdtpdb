# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Catalog/transaction service process.

The child owns the DuckDB catalog connection and the in-memory catalog graph.
Every mutation still happens inside the catalog service; the coordinator and
data workers receive a read-only replica or explicit RPC results.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import threading
import time
from pathlib import Path
from mdtpdb.runtime.net import free_tcp_port

import duckdb
import zmq

from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.model import DEFAULT_SCHEMA, Metadata
from mdtpdb.catalog.persistence.migrations import migrate_catalog
from mdtpdb.catalog.persistence.move_journal import CatalogMoveJournal
from mdtpdb.catalog.api.protocol import encode_request
from mdtpdb.catalog.rpc.rpc import CatalogRpcServer
from mdtpdb.catalog.operations.service import CatalogService
from mdtpdb.catalog.persistence.template import prepare_catalog
from mdtpdb.dml.scheduler.settings import DmlRuntimeSettings
from mdtpdb.dml.scheduler.write_service import DmlWriteScheduler
from mdtpdb.runtime.errors import StartupError
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.paths import ensure_writable_dir
from mdtpdb.runtime.process_job import ProcessJob
from mdtpdb.runtime.process_watchdog import start_parent_watchdog
from mdtpdb.metadata_service.client import MetadataServiceClient
from mdtpdb.runtime.duckdb_extensions import configure_duckdb_extensions
from mdtpdb.storage.files.s3 import configure_duckdb_s3


class _MetadataPublisher:
    """Owner of the catalog-to-read-model publication stream."""

    def __init__(self, repository, control_endpoint: str) -> None:
        self._repository = repository
        self._client = MetadataServiceClient(
            control_endpoint,
            control_endpoint=control_endpoint,
        )
        self._published_version: int | None = None

    def publish(self, *, strict: bool = False) -> None:
        try:
            version = int(self._repository.current_version())
            if self._published_version is None or version < self._published_version:
                self._client.publish(Metadata.get(), version)
            elif version > self._published_version:
                changes = self._repository.change_log_after(
                    self._published_version
                )
                for change_version, payload in changes:
                    self._client.apply_changes(change_version, payload)
            self._published_version = version
        except Exception as exc:
            # Catalog commits remain authoritative if publication is temporarily
            # unavailable. A restarted metadata service whose persisted snapshot
            # is empty/ahead needs a fresh baseline; transient transport errors
            # keep the last published version so the next commit retries only
            # the missing change sets.
            message = str(exc)
            if (
                "metadata is not ready" in message
                or "metadata version gap" in message
                or "metadata snapshot is not loaded" in message
            ):
                self._published_version = None
            log.exception("catalog: metadata publication failed")
            if strict:
                raise

    def publish_strict(self) -> None:
        self.publish(strict=True)

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass


def _open_catalog(config, metadata_control_endpoint: str):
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
        configure_duckdb_extensions(
            connection,
            getattr(config, "duckdb_extensions", None),
            install=True,
            load=True,
        )
        if config.s3.enabled:
            configure_duckdb_s3(connection, config.s3, install=True)
        migration = migrate_catalog(connection, config.metadata_db)
        created = migration["created"]
        altered = migration["altered"]
        if created:
            log.info("catalog: created tables %s", ", ".join(created))
        if altered:
            log.info("catalog: added columns %s", ", ".join(altered))
        repository = DuckDBMetadataRepository(connection)
        cleared = repository.clear_in_progress_requests()
        if cleared:
            log.info(
                "catalog: cleared %d unfinished idempotency request(s)",
                cleared,
            )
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

    publisher = _MetadataPublisher(repository, metadata_control_endpoint)
    service = CatalogService(
        repository,
        publisher.publish_strict,
        default_database=config.default_db_name,
        default_schema=DEFAULT_SCHEMA,
        parquet_compression=config.parquet.compression,
        read_only=config.read_only,
    )
    publisher.publish(strict=True)
    return connection, service, publisher


class _CatalogRpcFacade:
    """Catalog RPC surface plus the catalog-hosted DML write scheduler."""

    def __init__(self, service) -> None:
        self._service = service
        self._scheduler = None
        self._scheduler_stop_thread = None
        self._scheduler_lock = threading.RLock()

    def __getattr__(self, name: str):
        return getattr(self._service, name)

    def attach_write_scheduler(
        self,
        settings: dict,
        wal_path: str,
        coordinator_endpoints: list[str],
    ) -> list[str]:
        with self._scheduler_lock:
            if self._scheduler is not None:
                return list(self._scheduler.endpoints)
            scheduler = DmlWriteScheduler(
                metadata_getter=lambda: Metadata.get(),
                metadata_lock=self._service._lock,
                wal_path=str(wal_path),
                dml_settings=DmlRuntimeSettings(**settings),
                coordinator_endpoints=list(coordinator_endpoints),
            )
            self._scheduler = scheduler
            return list(scheduler.endpoints)

    def detach_write_scheduler(self) -> bool:
        with self._scheduler_lock:
            scheduler = self._scheduler
            self._scheduler = None
            if scheduler is not None:
                thread = threading.Thread(
                    target=scheduler.stop,
                    name="mdtpdb-write-scheduler-stop",
                    daemon=True,
                )
                self._scheduler_stop_thread = thread
                thread.start()
        return True

    def close_write_scheduler(self) -> None:
        self.detach_write_scheduler()
        with self._scheduler_lock:
            thread = self._scheduler_stop_thread
            self._scheduler_stop_thread = None
        if thread is not None:
            thread.join(timeout=15)


def _service_main(
    ready_queue,
    config,
    metadata_control_endpoint,
    endpoint,
) -> None:
    start_parent_watchdog()
    connection = None
    publisher = None
    server = None
    facade = None
    try:
        connection, service, publisher = _open_catalog(
            config,
            metadata_control_endpoint,
        )
        facade = _CatalogRpcFacade(service)
        server = CatalogRpcServer(facade, bind_endpoint=endpoint)
        ready_queue.put(("ok", server.endpoint))
        server.serve_forever()
    except Exception as exc:
        try:
            ready_queue.put(("error", str(exc)))
        except Exception:
            pass
        log.exception("catalog service process failed")
    finally:
        if facade is not None:
            try:
                facade.close_write_scheduler()
            except Exception:
                log.exception("catalog: write scheduler shutdown failed")
        if server is not None:
            server.close()
        if publisher is not None:
            publisher.close()
        if connection is not None:
            connection.close()


class CatalogServiceProcess:
    """Parent-side handle for the supervised catalog service child."""

    def __init__(
        self,
        config,
        metadata_control_endpoint: str,
        startup_timeout: float = 30.0,
        restart_delay: float = 0.5,
    ) -> None:
        self._context = mp.get_context("spawn")
        self._config = config
        self._metadata_control_endpoint = metadata_control_endpoint
        self._startup_timeout = float(startup_timeout)
        self._restart_delay = max(0.05, float(restart_delay))
        self.endpoint = f"tcp://127.0.0.1:{free_tcp_port()}"
        self._stop_requested = threading.Event()
        self._state_lock = threading.RLock()
        self._process = None
        self._job = None
        self._restart_callback = None
        self._launch()
        self._supervisor_thread = threading.Thread(
            target=self._supervise,
            name="mdtpdb-catalog-supervisor",
            daemon=True,
        )
        self._supervisor_thread.start()

    def set_restart_callback(self, callback) -> None:
        with self._state_lock:
            self._restart_callback = callback

    def _launch(self) -> None:
        with self._state_lock:
            if self._stop_requested.is_set():
                return
            ready = self._context.Queue()
            process = self._context.Process(
                target=_service_main,
                args=(
                    ready,
                    self._config,
                    self._metadata_control_endpoint,
                    self.endpoint,
                ),
                name="mdtpdb-catalog",
                daemon=True,
            )
            process.start()
            job = ProcessJob.attach(process)
            try:
                status, value = ready.get(timeout=self._startup_timeout)
            except Exception as exc:
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                raise StartupError(
                    "Catalog service did not start"
                ) from exc
            if status != "ok":
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                raise StartupError(
                    f"Cannot start catalog service: {value}"
                )
            if self._stop_requested.is_set():
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                return
            self._process = process
            self._job = job

    def _current_process(self):
        with self._state_lock:
            return self._process

    def _discard_current(self) -> None:
        with self._state_lock:
            process = self._process
            job = self._job
            self._process = None
            self._job = None
        if process is not None and process.is_alive():
            process.terminate()
            process.join(timeout=5)
        elif process is not None:
            process.join(timeout=1)
        if job is not None:
            job.close()

    def _notify_restart(self) -> None:
        with self._state_lock:
            callback = self._restart_callback
        if callback is None:
            return
        try:
            callback()
        except Exception:
            log.exception(
                "catalog service: restart callback failed"
            )

    def _supervise(self) -> None:
        while not self._stop_requested.is_set():
            process = self._current_process()
            if process is None:
                try:
                    self._launch()
                except Exception:
                    log.exception(
                        "catalog service: restart failed; retrying"
                    )
                    if self._stop_requested.wait(self._restart_delay):
                        break
                    continue
                self._notify_restart()
                process = self._current_process()
                if process is None:
                    if self._stop_requested.wait(self._restart_delay):
                        break
                    continue
            process.join()
            if self._stop_requested.is_set():
                break
            log.warning(
                "catalog service exited unexpectedly; restarting"
            )
            self._discard_current()
            if self._stop_requested.wait(self._restart_delay):
                break

    def close(self) -> None:
        if self._stop_requested.is_set():
            return
        self._stop_requested.set()
        process = self._current_process()
        if process is not None and process.is_alive():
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
        self._discard_current()
        thread = getattr(self, "_supervisor_thread", None)
        if thread is not None:
            thread.join(timeout=5)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
