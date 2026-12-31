# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""DML queue/WAL scheduler hosted by the catalog/transaction service.

The scheduler owns the durable DML WAL and per-table ordering, but not the DML
worker pool. Accepted jobs are executed by the coordinator's ``DmlExecutor``
through the coordinator RPC; results go back to the scheduler, which records
completion and exposes queue state to the coordinator.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from mdtpdb.dml.scheduler.queue import DmlQueue, DmlWal, parse_dml
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.rpc_timeouts import dml_rpc_timeout_ms
from mdtpdb.protocols.control.gateway_rpc import GatewayRpcServer, RpcClientPool
from mdtpdb.sql.rewrite import RewriteError


class _WriteSchedulerRpcServer(GatewayRpcServer):
    _ALLOWED = {
        "has_pending",
        "pause",
        "reset_wal",
        "resume",
        "snapshot",
        "active_queries",
        "cancel",
        "start",
        "submit",
        "job",
        "wal_status",
    }

    def _dispatch(self, method: str, args: list, kwargs: dict):
        if method not in self._ALLOWED:
            raise ValueError(
                f"write scheduler method '{method}' is not remotely callable"
            )
        return getattr(self._server, method)(*args, **kwargs)


class _WriteQueueFacade:
    def __init__(self, scheduler: "DmlWriteScheduler") -> None:
        self._scheduler = scheduler

    def submit(
        self,
        *,
        sql: str,
        user: str | None,
        database: str | None,
        wait: bool,
        wait_timeout: float | None,
    ) -> dict:
        spec = self._scheduler.parse_sql(sql, user, database)
        # WAIT is implemented by polling from the protocol gateway. Blocking
        # inside this RPC would hit the scheduler client's control timeout for
        # long-running jobs and report a misleading transport failure.
        spec.wait = False
        spec.wait_timeout = None
        job = self._scheduler.queue.submit(spec, user)
        return job.row()

    def start(self) -> bool:
        self._scheduler.start()
        return True

    def snapshot(self) -> list[dict]:
        return self._scheduler.queue.snapshot()

    def active_queries(self) -> list[dict]:
        return self._scheduler.queue.active_queries()

    def cancel(self, operation_id: str) -> dict:
        return self._scheduler.queue.cancel(str(operation_id))

    def job(self, operation_id: str) -> dict | None:
        return self._scheduler.queue.job_row(str(operation_id))

    def wal_status(self) -> dict:
        return self._scheduler.queue.wal_status()

    def has_pending(self) -> bool:
        return self._scheduler.queue.has_pending()

    def reset_wal(self) -> dict:
        return self._scheduler.queue.reset_wal()

    def pause(self, timeout: float | None = None) -> None:
        self._scheduler.queue.pause(timeout=timeout)

    def resume(self) -> None:
        self._scheduler.queue.resume()


class DmlWriteScheduler:
    """DML WAL/queue runtime living inside the catalog service process."""

    def __init__(
        self,
        *,
        metadata_getter,
        metadata_lock,
        wal_path: str,
        dml_settings,
        coordinator_endpoints: list[str],
        endpoint_count: int = 4,
    ) -> None:
        self._metadata_getter = metadata_getter
        self._metadata_lock = metadata_lock
        self._dml_settings = dml_settings
        self._coordinator = RpcClientPool(
            list(coordinator_endpoints),
            timeout_ms=dml_rpc_timeout_ms(dml_settings),
        )
        self._started = False
        self._closed = False
        wal = DmlWal(
            Path(wal_path),
            group_fsync=dml_settings.group_fsync,
            group_fsync_window_ms=dml_settings.group_fsync_window_ms,
            group_fsync_max_records=dml_settings.group_fsync_max_records,
            group_fsync_max_bytes=dml_settings.group_fsync_max_bytes,
        )
        self.queue = DmlQueue(
            self._execute,
            batch_execute=self._execute_batch,
            insert_batch_max=dml_settings.insert_batch_jobs,
            insert_batch_wait_ms=dml_settings.insert_batch_wait_ms,
            wal=wal,
            maxsize=dml_settings.queue_size,
            max_parallel_workers=dml_settings.max_parallel_workers,
            cancel_running=self._cancel_running,
        )
        self._facade = _WriteQueueFacade(self)
        self._rpc = _WriteSchedulerRpcServer(
            self._facade,
            endpoint_count=endpoint_count,
        )
        self.endpoints = self._rpc.endpoints

    def parse_sql(self, sql: str, user: str | None, database: str | None):
        spec = parse_dml(
            sql,
            None,
            user,
            database,
            metadata_lock=self._metadata_lock,
            metadata_getter=self._metadata_getter,
        )
        if spec is None:
            raise RewriteError(
                "DML target is no longer available",
                "XX000",
            )
        return spec

    def _recover_spec(self, record: dict):
        spec = self.parse_sql(
            record["sql"],
            record.get("user"),
            record.get("database"),
        )
        return spec

    def _cancel_running(self, operation_id: str) -> bool:
        return bool(
            self._coordinator.call(
                "cancel_dml_job",
                str(operation_id),
            )
        )

    @staticmethod
    def _queue_wait_seconds(job) -> float | None:
        if job.enqueued_at is None or job.started_at is None:
            return None
        return max(0.0, (job.started_at - job.enqueued_at).total_seconds())

    def _execute(self, job):
        return self._coordinator.call(
            "execute_dml_job",
            {
                "operation_id": job.operation_id,
                "sql": job.spec.sql,
                "user": job.user,
                "database": job.spec.database,
                "queue_wait_seconds": self._queue_wait_seconds(job),
            },
        )

    def _execute_batch(self, jobs):
        return self._coordinator.call(
            "execute_dml_batch",
            [
                {
                    "operation_id": job.operation_id,
                    "sql": job.spec.sql,
                    "user": job.user,
                    "database": job.spec.database,
                    "queue_wait_seconds": self._queue_wait_seconds(job),
                }
                for job in jobs
            ],
        )

    def start(self) -> None:
        if self._closed:
            raise RuntimeError("DML write scheduler is closed")
        if self._started:
            return
        self.queue.start()
        recovered = self.queue.recover(self._recover_spec)
        if recovered:
            log.info(
                "write scheduler: recovered %d queued DML job(s)",
                recovered,
            )
        self._started = True

    def stop(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.queue.stop()
        except Exception:
            log.exception("write scheduler: queue stop failed")
        try:
            self._rpc.close()
        except Exception:
            log.exception("write scheduler: RPC close failed")
        try:
            self._coordinator.close()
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


class DmlQueueClient:
    """Coordinator-side RPC client for the catalog-hosted DML scheduler."""

    def __init__(self, endpoints: list[str], detach=None) -> None:
        self._clients = RpcClientPool(list(endpoints))
        self._detach = detach
        self._closed = False

    def start(self) -> None:
        self._clients.call("start")

    def submit(self, spec, user: str | None):
        row = self._clients.call(
            "submit",
            sql=spec.sql,
            user=user,
            database=spec.database,
            wait=False,
            wait_timeout=None,
        )
        return RemoteDmlJob(row)

    def job(self, operation_id: str) -> dict | None:
        return self._clients.call("job", operation_id)

    def cancel(self, operation_id: str) -> dict:
        return self._clients.call("cancel", str(operation_id))

    def snapshot(self) -> list[dict]:
        return self._clients.call("snapshot")

    def active_queries(self) -> list[dict]:
        return self._clients.call("active_queries")

    def wal_status(self) -> dict:
        return self._clients.call("wal_status")

    def has_pending(self) -> bool:
        return bool(self._clients.call("has_pending"))

    def reset_wal(self) -> dict:
        return self._clients.call("reset_wal")

    def pause(self, timeout: float | None = None) -> None:
        self._clients.call("pause", timeout=timeout)

    def resume(self) -> None:
        self._clients.call("resume")

    def stop(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._detach is not None:
            try:
                self._detach()
            except Exception:
                log.warning(
                    "write scheduler: detach from catalog service failed",
                    exc_info=True,
                )
        try:
            self._clients.close()
        except Exception:
            pass

    def discard(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._clients.close()
        except Exception:
            pass

    close = stop
