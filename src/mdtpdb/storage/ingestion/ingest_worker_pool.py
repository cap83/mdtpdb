# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Pool of supervised streaming ingestion workers."""

from __future__ import annotations

import queue

from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    normalize_parquet_compression,
)
from mdtpdb.runtime.worker_supervisor import WorkerProcessSupervisor
from mdtpdb.storage.ingestion.ingest_worker import IngestionWorkerProcess


class IngestionLease:
    """Pinned ingestion worker endpoint for a direct gateway upload."""

    def __init__(self, pool, supervisor, endpoint: str) -> None:
        self._pool = pool
        self._supervisor = supervisor
        self.endpoint = endpoint

    def release(self, *, failed: bool = False) -> None:
        pool = self._pool
        if pool is None:
            return
        self._pool = None
        pool.release(self, failed=failed)


class IngestionWorkerPool:
    """Borrow one supervised ingestion worker per Flight upload."""

    def __init__(
        self,
        size: int,
        process_memory_mb: int = 0,
        parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
    ) -> None:
        size = int(size)
        if size < 1:
            raise ValueError("ingestion worker pool size must be >= 1")
        self.size = size
        self.process_memory_mb = int(process_memory_mb or 0)
        self.parquet_compression = normalize_parquet_compression(
            parquet_compression
        )
        self._free: queue.Queue = queue.Queue()
        self._supervisors: list[WorkerProcessSupervisor] = []
        try:
            for index in range(size):
                supervisor = WorkerProcessSupervisor(
                    lambda: IngestionWorkerProcess(
                        process_memory_mb=self.process_memory_mb,
                        parquet_compression=self.parquet_compression,
                    ),
                    name=f"ingestion-{index}",
                )
                self._supervisors.append(supervisor)
                self._free.put(supervisor)
        except Exception:
            self.close()
            raise

    def acquire(self) -> IngestionLease:
        supervisor = self._free.get()
        try:
            endpoint = supervisor.endpoint()
        except Exception:
            self._free.put(supervisor)
            raise
        return IngestionLease(self, supervisor, endpoint)

    def release(self, lease: IngestionLease, *, failed: bool = False) -> None:
        supervisor = lease._supervisor
        if failed:
            supervisor.invalidate()
        self._free.put(supervisor)

    def close(self) -> None:
        for supervisor in list(self._supervisors):
            try:
                supervisor.close()
            except Exception:
                pass
        self._supervisors.clear()
        while True:
            try:
                self._free.get_nowait()
            except queue.Empty:
                break

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
