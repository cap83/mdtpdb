"""Pool of supervised streaming ingestion workers."""

from __future__ import annotations

import queue

from mdtpdb.core.worker_supervisor import WorkerProcessSupervisor
from mdtpdb.storage.ingest_worker import IngestionWorkerProcess


class IngestionWorkerPool:
    """Borrow one supervised ingestion worker per Flight upload."""

    def __init__(self, size: int, process_memory_mb: int = 0) -> None:
        size = int(size)
        if size < 1:
            raise ValueError("ingestion worker pool size must be >= 1")
        self.size = size
        self.process_memory_mb = int(process_memory_mb or 0)
        self._free: queue.Queue = queue.Queue()
        self._supervisors: list[WorkerProcessSupervisor] = []
        try:
            for index in range(size):
                supervisor = WorkerProcessSupervisor(
                    lambda: IngestionWorkerProcess(
                        process_memory_mb=self.process_memory_mb,
                    ),
                    name=f"ingestion-{index}",
                )
                self._supervisors.append(supervisor)
                self._free.put(supervisor)
        except Exception:
            self.close()
            raise

    def write_stream(self, *args, **kwargs) -> dict:
        supervisor = self._free.get()
        try:
            return supervisor.write_stream(*args, **kwargs)
        finally:
            self._free.put(supervisor)

    def write_partitioned_stream(self, *args, **kwargs) -> dict:
        supervisor = self._free.get()
        try:
            return supervisor.write_partitioned_stream(*args, **kwargs)
        finally:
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
