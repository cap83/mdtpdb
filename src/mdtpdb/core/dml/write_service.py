"""DML queue/WAL service process.

The write scheduler owns the durable DML WAL and per-table ordering, but not
the DML worker pool. Accepted jobs are executed by the coordinator's
``DmlExecutor`` through the coordinator RPC; results go back to the scheduler,
which records completion and exposes queue state to the coordinator.
"""

from __future__ import annotations

import multiprocessing as mp
import threading
from pathlib import Path
from types import SimpleNamespace

from mdtpdb.catalog.mirror import CatalogMirror
from mdtpdb.catalog.rpc import CatalogRpcServiceProxy
from mdtpdb.core.dml.queue import DmlQueue, DmlWal, parse_dml
from mdtpdb.core.errors import StartupError
from mdtpdb.core.logger import log
from mdtpdb.core.process_job import ProcessJob
from mdtpdb.core.process_watchdog import start_parent_watchdog
from mdtpdb.protocols.gateway_rpc import (
    GatewayRpcServer,
    RpcClientPool,
)
from mdtpdb.sql.rewrite import RewriteError


class _WriteSchedulerRpcServer(GatewayRpcServer):
    _ALLOWED = {"has_pending", "reset_wal", "snapshot", "submit"}

    def _dispatch(self, method: str, args: list, kwargs: dict):
        if method not in self._ALLOWED:
            raise ValueError(f"write scheduler method '{method}' is not remotely callable")
        return getattr(self._server, method)(*args, **kwargs)


class _WriteQueueFacade:
    def __init__(self, queue, catalog, mirror, metadata_lock) -> None:
        self._queue = queue
        self._catalog = catalog
        self._mirror = mirror
        self._metadata_lock = metadata_lock

    def submit(
        self,
        *,
        sql: str,
        user: str | None,
        database: str | None,
        wait: bool,
        wait_timeout: float | None,
    ) -> dict:
        with self._metadata_lock:
            metadata = self._mirror.sync(self._catalog)
            spec = parse_dml(sql, metadata, user, database)
        if spec is None:
            raise RewriteError(
                "DML target is no longer available",
                "XX000",
            )
        spec.wait = bool(wait)
        spec.wait_timeout = wait_timeout
        job = self._queue.submit(spec, user)
        if spec.wait:
            if not job.wait(spec.wait_timeout):
                raise RewriteError(
                    f"DML wait timeout after {spec.wait_timeout:g}s",
                    "57014",
                )
            if job.status != "succeeded":
                raise RewriteError(
                    job.error or "DML job failed",
                    job.error_code or "XX000",
                )
        return job.row()

    def snapshot(self) -> list[dict]:
        return self._queue.snapshot()

    def has_pending(self) -> bool:
        return self._queue.has_pending()

    def reset_wal(self) -> dict:
        return self._queue.reset_wal()


def _service_main(
    ready_queue,
    stop_event,
    wal_path: str,
    dml_settings,
    catalog_endpoint: str,
    coordinator_endpoints: list[str],
) -> None:
    start_parent_watchdog()
    coordinator = None
    catalog = None
    queue = None
    rpc = None
    ready_sent = False
    try:
        coordinator = RpcClientPool(coordinator_endpoints)
        catalog = CatalogRpcServiceProxy(catalog_endpoint)
        mirror = CatalogMirror()
        mirror.load(catalog)
        metadata_lock = threading.RLock()

        def execute(job):
            return coordinator.call(
                "execute_dml_job",
                {
                    "operation_id": job.operation_id,
                    "sql": job.spec.sql,
                    "user": job.user,
                    "database": job.spec.database,
                },
            )

        def batch_execute(jobs):
            return coordinator.call(
                "execute_dml_batch",
                [
                    {
                        "operation_id": job.operation_id,
                        "sql": job.spec.sql,
                        "user": job.user,
                        "database": job.spec.database,
                    }
                    for job in jobs
                ],
            )

        wal = DmlWal(
            Path(wal_path),
            group_fsync=dml_settings.group_fsync,
            group_fsync_window_ms=dml_settings.group_fsync_window_ms,
            group_fsync_max_records=dml_settings.group_fsync_max_records,
            group_fsync_max_bytes=dml_settings.group_fsync_max_bytes,
        )
        queue = DmlQueue(
            execute,
            batch_execute=batch_execute,
            insert_batch_max=dml_settings.insert_batch_jobs,
            insert_batch_wait_ms=dml_settings.insert_batch_wait_ms,
            wal=wal,
            maxsize=dml_settings.queue_size,
            max_parallel_workers=dml_settings.max_parallel_workers,
        )
        queue.start()

        def recover_spec(record: dict):
            with metadata_lock:
                metadata = mirror.sync(catalog)
                spec = parse_dml(
                    record["sql"],
                    metadata,
                    record.get("user"),
                    record.get("database"),
                )
            if spec is None:
                raise RuntimeError(
                    "recovered DML target is no longer available"
                )
            return spec

        recovered = queue.recover(recover_spec)
        if recovered:
            log.info(
                "write scheduler: recovered %d queued DML job(s)",
                recovered,
            )
        facade = _WriteQueueFacade(
            queue,
            catalog,
            mirror,
            metadata_lock,
        )
        rpc = _WriteSchedulerRpcServer(facade, endpoint_count=4)
        ready_queue.put(("ok", rpc.endpoints))
        ready_sent = True
        stop_event.wait()
    except BaseException as exc:
        if not ready_sent:
            try:
                ready_queue.put(("error", str(exc)))
            except Exception:
                pass
        else:
            log.exception("write scheduler service failed")
    finally:
        if rpc is not None:
            try:
                rpc.close()
            except Exception:
                pass
        if queue is not None:
            try:
                queue.stop()
            except Exception:
                pass
        if catalog is not None:
            try:
                catalog.close()
            except Exception:
                pass
        if coordinator is not None:
            try:
                coordinator.close()
            except Exception:
                pass


class RemoteDmlJob:
    """DML job view returned by the write scheduler."""

    def __init__(self, row: dict) -> None:
        self.operation_id = str(row.get("operation_id") or "")
        self.spec = SimpleNamespace(kind=str(row.get("kind") or ""))
        self.status = str(row.get("status") or "")
        self.rows_affected = row.get("rows_affected")
        self.error = row.get("error")
        self.error_code = row.get("error_code")

    def wait(self, timeout: float | None = None) -> bool:
        return self.status not in ("queued", "running")


class WriteSchedulerProcess:
    """Coordinator-side facade and child-process handle for DML scheduling."""

    def __init__(
        self,
        dml_settings,
        wal_path: str,
        catalog_endpoint: str,
        coordinator_endpoints: list[str],
        startup_timeout: float = 30.0,
    ) -> None:
        self._context = mp.get_context("spawn")
        self._ready = self._context.Queue()
        self._stop_event = self._context.Event()
        self._process = self._context.Process(
            target=_service_main,
            args=(
                self._ready,
                self._stop_event,
                str(wal_path),
                dml_settings,
                str(catalog_endpoint),
                list(coordinator_endpoints),
            ),
            name="mdtpdb-dml-write",
            daemon=True,
        )
        self._process.start()
        self._job = ProcessJob.attach(self._process)
        self._clients = None
        self._closed = False
        try:
            status, value = self._ready.get(timeout=startup_timeout)
        except Exception as exc:
            self._shutdown_process()
            raise StartupError("DML write scheduler did not start") from exc
        if status != "ok":
            self._shutdown_process()
            raise StartupError(
                f"Cannot start DML write scheduler: {value}"
            )
        self._clients = RpcClientPool(list(value))

    def _shutdown_process(self) -> None:
        self._stop_event.set()
        self._process.join(timeout=15)
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(timeout=5)
        if getattr(self, "_job", None) is not None:
            self._job.close()
            self._job = None

    def submit(self, spec, user: str | None):
        if self._clients is None:
            raise StartupError("DML write scheduler is not running")
        row = self._clients.call(
            "submit",
            sql=spec.sql,
            user=user,
            database=spec.database,
            wait=bool(spec.wait),
            wait_timeout=spec.wait_timeout,
        )
        return RemoteDmlJob(row)

    def snapshot(self) -> list[dict]:
        return self._clients.call("snapshot")

    def has_pending(self) -> bool:
        return bool(self._clients.call("has_pending"))

    def reset_wal(self) -> dict:
        return self._clients.call("reset_wal")

    def stop(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._clients is not None:
            try:
                self._clients.close()
            except Exception:
                pass
            self._clients = None
        self._shutdown_process()

    close = stop

    def __del__(self):
        try:
            self.stop()
        except Exception:
            pass
