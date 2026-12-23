# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Compaction planning/GC service process.

The planner owns no SQL engine and no merge execution: it maintains a
read-only catalog mirror, plans batches, takes partition leases, commits
manifest changes through the catalog RPC (refreshing the coordinator mirror) and
asks the coordinator to run each merge batch on its supervised merge worker.
"""

from __future__ import annotations

from mdtpdb.catalog.metadata.mirror import CatalogMirror
from mdtpdb.catalog.rpc.rpc import CatalogRpcServiceProxy
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.process_watchdog import start_parent_watchdog
from mdtpdb.runtime.rpc_service_process import RpcServiceProcess
from mdtpdb.protocols.control.gateway_rpc import (
    GatewayRpcServer,
    RpcClientPool,
)
from mdtpdb.storage.compaction.worker import CompactionWorker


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
            parquet_compression=config.parquet.compression,
            temp_root=config.temp_root,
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
            worker.cleanup()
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


class CompactionServiceProcess(RpcServiceProcess):
    """Coordinator-side facade and supervised handle for compaction."""

    def __init__(
        self,
        config,
        catalog_endpoint: str,
        coordinator_endpoints: list[str],
        startup_timeout: float = 30.0,
    ) -> None:
        self.config = config.compaction
        super().__init__(
            target=_service_main,
            args=(
                str(catalog_endpoint),
                list(coordinator_endpoints),
                config,
            ),
            name="mdtpdb-compaction",
            startup_timeout=startup_timeout,
        )

    def compact(
        self,
        database: str | None = None,
        schema: str | None = None,
        table: str | None = None,
        force: bool = True,
    ) -> dict:
        return self.call(
            "compact",
            database=database,
            schema=schema,
            table=table,
            force=force,
        )

    def stats_snapshot(self) -> dict:
        return self.call("stats_snapshot")

    def status_snapshot(self) -> dict:
        return self.call("status_snapshot")

    def runs_snapshot(self) -> list[dict]:
        return self.call("runs_snapshot")

    def errors_snapshot(self) -> list[dict]:
        return self.call("errors_snapshot")

    def table_results_snapshot(self) -> dict:
        return self.call("table_results_snapshot")
