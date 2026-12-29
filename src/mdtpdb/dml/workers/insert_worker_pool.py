# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Pool of supervised DML worker processes."""

from __future__ import annotations

import queue
import threading

from mdtpdb.dml.workers.insert_worker import (
    InsertWorkerError,
    InsertWorkerProcess,
)
from mdtpdb.runtime.logger import log
from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    normalize_parquet_compression,
)


class DmlWorkerPool:
    """Borrow a DML worker for one job and return it to the pool.

    The coordinator's DML queue already enforces per-table order. This pool
    supplies parallel workers for independent tables and replaces a worker
    whose process disappeared after a transport/runtime failure.
    """

    def __init__(
        self,
        size: int,
        memory_limit_mb: int = 0,
        threads: int = 0,
        process_memory_mb: int = 0,
        timeout_seconds: int = 86_400,
        parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
        temp_root: str | None = None,
    ) -> None:
        size = int(size)
        if size < 1:
            raise ValueError("DML worker pool size must be >= 1")
        self.size = size
        self.memory_limit_mb = int(memory_limit_mb or 0)
        self.threads = int(threads or 0)
        self.process_memory_mb = int(process_memory_mb or 0)
        self.timeout_seconds = int(timeout_seconds or 0)
        self.temp_root = temp_root
        self.parquet_compression = normalize_parquet_compression(
            parquet_compression
        )
        self.timeout_ms = (
            self.timeout_seconds * 1000 if self.timeout_seconds > 0 else -1
        )
        self._closed = False
        self._free: queue.Queue = queue.Queue()
        self._workers: list[InsertWorkerProcess] = []
        self._lock = threading.Lock()
        self._active_lock = threading.Lock()
        self._active_operations: dict[str, InsertWorkerProcess] = {}
        try:
            for _ in range(size):
                worker = InsertWorkerProcess(
                    memory_limit_mb=self.memory_limit_mb,
                    threads=self.threads,
                    process_memory_mb=self.process_memory_mb,
                    timeout_ms=self.timeout_ms,
                    parquet_compression=self.parquet_compression,
                    temp_root=self.temp_root,
                )
                self._workers.append(worker)
                self._free.put(worker)
        except Exception:
            self.close()
            raise

    def _acquire(self) -> InsertWorkerProcess:
        if self._closed:
            raise InsertWorkerError("DML worker pool is closed")
        return self._free.get()

    def _release(self, worker: InsertWorkerProcess) -> None:
        if self._closed:
            try:
                worker.close()
            except Exception:
                pass
            return
        if worker.is_alive():
            self._free.put(worker)
            return
        log.warning("dml worker process died; starting a replacement")
        with self._lock:
            if worker in self._workers:
                self._workers.remove(worker)
            try:
                worker.close()
            except Exception:
                pass
            try:
                replacement = InsertWorkerProcess(
                    memory_limit_mb=self.memory_limit_mb,
                    threads=self.threads,
                    process_memory_mb=self.process_memory_mb,
                    timeout_ms=self.timeout_ms,
                    parquet_compression=self.parquet_compression,
                    temp_root=self.temp_root,
                )
            except Exception:
                log.exception("dml: cannot replace failed worker")
                return
            self._workers.append(replacement)
            self._free.put(replacement)

    @staticmethod
    def _operation_ids(kwargs: dict) -> set[str]:
        operation_ids: set[str] = set()
        operation_id = kwargs.get("operation_id")
        if operation_id:
            operation_ids.add(str(operation_id))
        job = kwargs.get("job")
        if isinstance(job, dict) and job.get("operation_id"):
            operation_ids.add(str(job["operation_id"]))
        for item in kwargs.get("jobs") or []:
            if isinstance(item, dict) and item.get("operation_id"):
                operation_ids.add(str(item["operation_id"]))
        return operation_ids

    def _call(self, method: str, **kwargs):
        worker = self._acquire()
        reset_cancel = getattr(worker, "reset_cancel", None)
        if reset_cancel is not None:
            reset_cancel()
        operation_ids = self._operation_ids(kwargs)
        if operation_ids:
            with self._active_lock:
                for operation_id in operation_ids:
                    self._active_operations[operation_id] = worker
        try:
            result = getattr(worker, method)(**kwargs)
        except Exception:
            self._release(worker)
            raise
        finally:
            if operation_ids:
                with self._active_lock:
                    for operation_id in operation_ids:
                        if self._active_operations.get(operation_id) is worker:
                            self._active_operations.pop(operation_id, None)
        self._release(worker)
        return result

    def cancel(self, operation_id: str) -> bool:
        with self._active_lock:
            worker = self._active_operations.get(str(operation_id))
        if worker is None:
            return False
        cancel = getattr(worker, "cancel", None)
        if cancel is None:
            return False
        cancel()
        return True

    def execute_insert_batch(self, **kwargs) -> list[int]:
        return self._call("execute_insert_batch", **kwargs)

    def execute_partitioned_insert(self, **kwargs) -> dict:
        return self._call("execute_partitioned_insert", **kwargs)

    def execute_dml_rewrite(self, **kwargs) -> dict:
        return self._call("execute_dml_rewrite", **kwargs)

    def execute_partitioned_dml(self, **kwargs) -> dict:
        return self._call("execute_partitioned_dml", **kwargs)

    def execute_reorder(self, **kwargs) -> dict:
        return self._call("execute_reorder", **kwargs)

    def execute_partitioned_reorder(self, **kwargs) -> dict:
        return self._call("execute_partitioned_reorder", **kwargs)

    def close(self) -> None:
        self._closed = True
        for worker in list(self._workers):
            try:
                worker.close()
            except Exception:
                pass
        self._workers.clear()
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
