# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Process-isolated parquet merge for compaction.

The compaction coordinator still selects files, owns leases, performs manifest
CAS and schedules garbage collection. This worker performs only the heavy
DuckDB COPY and fsync for one merge batch.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import threading
from pathlib import Path
from uuid import uuid4

import duckdb
import zmq

from mdtpdb.catalog.api.protocol import decode_request, encode_request
from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    duckdb_compression,
    normalize_parquet_compression,
)
from mdtpdb.runtime.process_job import ProcessJob
from mdtpdb.runtime.process_watchdog import start_parent_watchdog
from mdtpdb.sql.text import quote_string_literal
from mdtpdb.runtime.worker_limits import (
    configure_duckdb_connection,
    make_worker_temp_directory,
    remove_worker_temp_directory,
)
from mdtpdb.storage.files.store import fsync_directory, fsync_file


class CompactionMergeWorkerError(RuntimeError):
    """The compaction merge worker is unavailable or rejected a batch."""


def execute_merge_batch(
    payload: dict,
    *,
    memory_limit_mb: int = 0,
    threads: int = 0,
    parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
    temp_directory: str | None = None,
) -> dict:
    folder = Path(payload["folder"])
    files = payload["files"]
    max_batch_seconds = float(payload.get("max_batch_seconds") or 0)
    if not isinstance(files, list) or len(files) < 2:
        raise ValueError("merge batch requires at least two files")
    out_name = f"merged-{uuid4().hex[:12]}.parquet"
    out_path = folder / out_name
    connection = duckdb.connect(":memory:")
    configure_duckdb_connection(
        connection,
        memory_limit_mb=memory_limit_mb,
        threads=threads,
        temp_directory=temp_directory,
    )
    interrupted = threading.Event()
    timer = None

    def interrupt_merge() -> None:
        interrupted.set()
        try:
            connection.interrupt()
        except Exception:
            pass

    if max_batch_seconds > 0:
        timer = threading.Timer(max_batch_seconds, interrupt_merge)
        timer.daemon = True
        timer.start()
    try:
        connection.execute(
            "COPY (SELECT * FROM read_parquet([{}])) "
            "TO {} (FORMAT parquet, COMPRESSION {})".format(
                ", ".join(
                    quote_string_literal(str(folder / name))
                    for name in files
                ),
                quote_string_literal(str(out_path)),
                duckdb_compression(parquet_compression),
            )
        )
        fsync_file(out_path)
        fsync_directory(folder)
    except Exception as exc:
        out_path.unlink(missing_ok=True)
        if interrupted.is_set():
            return {"merged": False, "timeout": True}
        raise
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()
    return {
        "merged": True,
        "timeout": False,
        "name": out_name,
    }


def _worker_main(
    ready_queue,
    memory_limit_mb: int = 0,
    threads: int = 0,
    parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
    temp_root: str | None = None,
) -> None:
    start_parent_watchdog()
    temp_path = make_worker_temp_directory(temp_root, "compaction")
    temp_directory = str(temp_path) if temp_path is not None else None
    context = zmq.Context()
    socket = context.socket(zmq.REP)
    socket.setsockopt(zmq.LINGER, 0)
    port = socket.bind_to_random_port("tcp://127.0.0.1")
    ready_queue.put(f"tcp://127.0.0.1:{port}")
    try:
        while True:
            try:
                request = json.loads(socket.recv().decode("utf-8"))
            except Exception as exc:
                response = {"ok": False, "error": f"invalid request: {exc}"}
            else:
                try:
                    envelope = decode_request(request)
                except Exception as exc:
                    response = {"ok": False, "error": f"invalid envelope: {exc}"}
                else:
                    if envelope.op == "stop":
                        socket.send(
                            json.dumps(
                                {
                                    "protocol": 1,
                                    "request_id": envelope.request_id,
                                    "ok": True,
                                }
                            ).encode("utf-8")
                        )
                        break
                    try:
                        if envelope.op != "merge_batch":
                            raise ValueError(
                                f"unknown compaction worker op: {envelope.op}"
                            )
                        result = execute_merge_batch(
                            envelope.payload,
                            memory_limit_mb=memory_limit_mb,
                            threads=threads,
                            parquet_compression=parquet_compression,
                            temp_directory=temp_directory,
                        )
                    except Exception as exc:
                        response = {
                            "protocol": 1,
                            "request_id": envelope.request_id,
                            "ok": False,
                            "error": str(exc),
                        }
                    else:
                        response = {
                            "protocol": 1,
                            "request_id": envelope.request_id,
                            "ok": True,
                            **result,
                        }
            try:
                socket.send(json.dumps(response).encode("utf-8"))
            except Exception:
                break
    finally:
        try:
            socket.close(linger=0)
        except Exception:
            pass
        try:
            context.term()
        except Exception:
            pass
        remove_worker_temp_directory(temp_path)


class CompactionMergeWorkerProcess:
    """Coordinator-side handle for the compaction merge worker process."""

    def __init__(
        self,
        startup_timeout: float = 20.0,
        timeout_ms: int = 300_000,
        memory_limit_mb: int = 0,
        threads: int = 0,
        process_memory_mb: int = 0,
        parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
        temp_root: str | None = None,
    ) -> None:
        self._context = mp.get_context("spawn")
        self._ready = self._context.Queue()
        compression = normalize_parquet_compression(parquet_compression)
        self._process = self._context.Process(
            target=_worker_main,
            args=(
                self._ready,
                memory_limit_mb,
                threads,
                compression,
                temp_root,
            ),
            name="mdtpdb-compaction-merge",
            daemon=True,
        )
        self._process.start()
        self._job = ProcessJob.attach(
            self._process,
            memory_limit_mb=process_memory_mb,
        )
        try:
            self.endpoint = self._ready.get(timeout=startup_timeout)
        except Exception:
            self._process.terminate()
            if self._job is not None:
                self._job.close()
            raise
        self.timeout_ms = timeout_ms
        self._lock = threading.RLock()
        self._zmq = zmq.Context()
        self._socket = self._connect()

    def _connect(self):
        socket = self._zmq.socket(zmq.REQ)
        socket.setsockopt(zmq.LINGER, 0)
        socket.setsockopt(zmq.RCVTIMEO, self.timeout_ms)
        socket.setsockopt(zmq.SNDTIMEO, self.timeout_ms)
        socket.connect(self.endpoint)
        return socket

    def merge_batch(
        self,
        *,
        folder: str,
        files: list[str],
        max_batch_seconds: float,
    ) -> dict:
        request = encode_request(
            "merge_batch",
            {
                "folder": folder,
                "files": list(files),
                "max_batch_seconds": float(max_batch_seconds),
            },
        )
        with self._lock:
            try:
                self._socket.send(json.dumps(request).encode("utf-8"))
                payload = json.loads(self._socket.recv().decode("utf-8"))
            except zmq.Again as exc:
                self.close()
                raise CompactionMergeWorkerError(
                    "compaction merge worker timeout"
                ) from exc
            except Exception as exc:
                self.close()
                raise CompactionMergeWorkerError(
                    f"compaction merge worker request failed: {exc}"
                ) from exc
            if not payload.get("ok"):
                raise CompactionMergeWorkerError(
                    str(payload.get("error") or "compaction merge worker error")
                )
            return payload

    def is_alive(self) -> bool:
        return self._process.is_alive()

    def close(self) -> None:
        try:
            with self._lock:
                self._socket.setsockopt(zmq.RCVTIMEO, 5000)
                self._socket.setsockopt(zmq.SNDTIMEO, 5000)
                self._socket.send(
                    json.dumps(encode_request("stop", {})).encode("utf-8")
                )
                self._socket.recv()
        except Exception:
            pass
        try:
            self._socket.close(linger=0)
        except Exception:
            pass
        try:
            self._zmq.term()
        except Exception:
            pass
        self._process.join(timeout=5)
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(timeout=5)
        if getattr(self, "_job", None) is not None:
            self._job.close()
            self._job = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
