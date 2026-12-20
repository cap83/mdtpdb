# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Supervision wrapper for a long-lived worker process."""

from __future__ import annotations

import threading

from mdtpdb.runtime.logger import log


class WorkerProcessSupervisor:
    """Own one worker process and replace it after a failed request.

    The worker is created eagerly so startup can verify that the process can
    actually start. A request failure discards the worker; the next request
    creates a fresh one. This is deliberately one-at-a-time: it gives
    ingestion/compaction workers recovery without a concurrency policy.
    """

    def __init__(self, factory, name: str = "worker") -> None:
        self._factory = factory
        self.name = name
        self._lock = threading.Lock()
        self._closed = False
        self._worker = factory()

    def is_alive(self) -> bool:
        with self._lock:
            return self._worker is not None and self._worker.is_alive()

    def call(self, method: str, *args, **kwargs):
        with self._lock:
            if self._closed:
                raise RuntimeError(f"{self.name} supervisor is closed")
            if self._worker is None or not self._worker.is_alive():
                log.warning("%s worker died; starting a replacement", self.name)
                self._worker = self._factory()
            worker = self._worker
            try:
                return getattr(worker, method)(*args, **kwargs)
            except Exception:
                self._worker = None
                try:
                    worker.close()
                except Exception:
                    pass
                raise

    def endpoint(self) -> str:
        with self._lock:
            if self._closed:
                raise RuntimeError(f"{self.name} supervisor is closed")
            if self._worker is None or not self._worker.is_alive():
                log.warning("%s worker died; starting a replacement", self.name)
                self._worker = self._factory()
            worker = self._worker
        endpoint = getattr(worker, "endpoint", None)
        if not endpoint:
            raise RuntimeError(f"{self.name} worker has no direct endpoint")
        return str(endpoint)

    def invalidate(self) -> None:
        with self._lock:
            worker = self._worker
            self._worker = None
        if worker is not None:
            try:
                worker.close()
            except Exception:
                pass

    def merge_batch(self, *args, **kwargs):
        return self.call("merge_batch", *args, **kwargs)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            worker = self._worker
            self._worker = None
        if worker is not None:
            try:
                worker.close()
            except Exception:
                log.exception("%s worker: shutdown failed", self.name)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
