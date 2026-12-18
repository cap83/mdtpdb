"""Compaction planning/GC service process.

The planner owns no SQL engine and no merge execution: it maintains a
read-only catalog mirror, plans batches, takes partition leases, commits
manifest changes through the catalog RPC (refreshing the coordinator mirror) and
asks the coordinator to run each merge batch on its supervised merge worker.
"""

from __future__ import annotations

import multiprocessing as mp

from mdtpdb.catalog.mirror import CatalogMirror
from mdtpdb.catalog.rpc import CatalogRpcServiceProxy
from mdtpdb.core.errors import StartupError
from mdtpdb.core.logger import log
from mdtpdb.core.process_job import ProcessJob
from mdtpdb.core.process_watchdog import start_parent_watchdog
from mdtpdb.protocols.gateway_rpc import (
    GatewayRpcServer,
    RpcClientPool,
)
from mdtpdb.storage.compaction import CompactionWorker


class _CompactionRpcServer(GatewayRpcServer):
    """Expose only the compaction control/status surface to the coordinator."""

    _ALLOWED = {
        "compact",
        "errors_snapshot",
        "runs_snapshot",
        "stats_snapshot",
        "status_snapshot",
        "table_results_snapshot",
    }

    def _dispatch(self, method: str, args: list, kwargs: dict):
        if method not in self._ALLOWED:
            raise ValueError(f"compaction method '{method}' is not remotely callable")
        return getattr(self._server, method)(*args, **kwargs)


class _RemoteMergeWorker:
    def __init__(self, coordinator: RpcClientPool) -> None:
        self._coordinator = coordinator

    def merge_batch(
        self,
        *,
        folder: str,
        files: list[str],
        max_batch_seconds: float,
    ) -> dict:
        return self._coordinator.call(
            "merge_batch",
            folder=folder,
            files=list(files),
            max_batch_seconds=max_batch_seconds,
        )


def _service_main(
    ready_queue,
    stop_event,
    catalog_endpoint: str,
    coordinator_endpoints: list[str],
    config,
) -> None:
    start_parent_watchdog()
    coordinator = None
    catalog = None
    worker = None
    rpc = None
    worker_started = False
    ready_sent = False
    try:
        coordinator = RpcClientPool(coordinator_endpoints)
        mirror = CatalogMirror()

        def on_catalog_mutation() -> None:
            mirror.sync(catalog)
            coordinator.call("mirror_refresh")

        catalog = CatalogRpcServiceProxy(
            catalog_endpoint,
            on_mutation=on_catalog_mutation,
        )
        mirror.load(catalog)
        worker = CompactionWorker(
            catalog,
            lambda: mirror.sync(catalog),
            config.compaction,
            dml_pending=lambda: bool(coordinator.call("dml_pending")),
            merge_worker=_RemoteMergeWorker(coordinator),
        )
        if config.compaction.enabled:
            worker.start()
            worker_started = True
        rpc = _CompactionRpcServer(worker, endpoint_count=2)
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
            log.exception("compaction maintenance service failed")
    finally:
        if rpc is not None:
            try:
                rpc.close()
            except Exception:
                pass
        if worker is not None:
            worker.stop()
            if worker_started:
                worker.join(timeout=5)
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


class CompactionServiceProcess:
    """Coordinator-side facade and child-process handle for compaction."""

    def __init__(
        self,
        config,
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
                str(catalog_endpoint),
                list(coordinator_endpoints),
                config,
            ),
            name="mdtpdb-compaction",
            daemon=True,
        )
        self.config = config.compaction
        self._process.start()
        self._job = ProcessJob.attach(self._process)
        self._clients = None
        self._closed = False
        try:
            status, value = self._ready.get(timeout=startup_timeout)
        except Exception as exc:
            self._shutdown_process()
            raise StartupError("Compaction service did not start") from exc
        if status != "ok":
            self._shutdown_process()
            raise StartupError(f"Cannot start compaction service: {value}")
        self._clients = RpcClientPool(list(value))

    def _shutdown_process(self) -> None:
        self._stop_event.set()
        self._process.join(timeout=10)
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(timeout=5)
        if getattr(self, "_job", None) is not None:
            self._job.close()
            self._job = None

    def _call(self, method: str, *args, **kwargs):
        if self._clients is None:
            raise StartupError("Compaction service is not running")
        return self._clients.call(method, *args, **kwargs)

    def compact(
        self,
        database: str | None = None,
        schema: str | None = None,
        table: str | None = None,
        force: bool = True,
    ) -> dict:
        return self._call(
            "compact",
            database=database,
            schema=schema,
            table=table,
            force=force,
        )

    def stats_snapshot(self) -> dict:
        return self._call("stats_snapshot")

    def status_snapshot(self) -> dict:
        return self._call("status_snapshot")

    def runs_snapshot(self) -> list[dict]:
        return self._call("runs_snapshot")

    def errors_snapshot(self) -> list[dict]:
        return self._call("errors_snapshot")

    def table_results_snapshot(self) -> dict:
        return self._call("table_results_snapshot")

    def close(self) -> None:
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

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
