"""Process-isolated Flight ingestion writer.

The coordinator validates the target, prepares the catalog destination and
streams Arrow record batches. This worker converts the stream to parquet,
fsyncs it and atomically publishes the prepared file. It never touches the
catalog.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import threading
from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq
import zmq

from mdtpdb.catalog.metadata_codec import decode_metadata
from mdtpdb.catalog.protocol import decode_request, encode_request
from mdtpdb.core.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    normalize_parquet_compression,
    pyarrow_compression,
)
from mdtpdb.core.process_job import ProcessJob
from mdtpdb.core.process_watchdog import start_parent_watchdog
from mdtpdb.storage.files import fsync_directory, fsync_file
from mdtpdb.storage.partitioned_staging import (
    begin_partitioned_staging,
    close_partitioned_staging,
    finish_partitioned_staging,
    write_partitioned_batch,
)


class IngestionWorkerError(RuntimeError):
    """The ingestion worker is unavailable or rejected a stream."""


def encode_record_batch(batch: pa.RecordBatch) -> bytes:
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, batch.schema) as writer:
        writer.write_batch(batch)
    return sink.getvalue().to_pybytes()


def decode_record_batch(data: bytes) -> pa.RecordBatch:
    reader = pa.ipc.open_stream(pa.BufferReader(data))
    return reader.read_next_batch()


def _begin_partitioned_state(
    payload: dict,
    parquet_compression: str,
) -> dict:
    metadata = decode_metadata(payload.get("metadata"))
    return begin_partitioned_staging(
        metadata,
        database=str(payload.get("database") or ""),
        schema=str(payload.get("schema") or ""),
        table=str(payload.get("table") or ""),
        staging_dir=payload.get("staging_dir"),
        operation_id=str(payload.get("operation_id") or ""),
        parquet_compression=parquet_compression,
    )


def _worker_main(
    ready_queue,
    parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
) -> None:
    start_parent_watchdog()
    context = zmq.Context()
    socket = context.socket(zmq.REP)
    socket.setsockopt(zmq.LINGER, 0)
    port = socket.bind_to_random_port("tcp://127.0.0.1")
    ready_queue.put(f"tcp://127.0.0.1:{port}")
    state = None
    try:
        while True:
            parts = socket.recv_multipart()
            try:
                request = json.loads(parts[0].decode("utf-8"))
                envelope = decode_request(request)
            except Exception as exc:
                response = {"ok": False, "error": f"invalid request: {exc}"}
            else:
                op = envelope.op
                if op == "stop":
                    if state is not None:
                        _close_state(state, commit=False)
                        state = None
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
                    if op == "begin":
                        if state is not None:
                            _close_state(state, commit=False)
                        file_path = Path(str(envelope.payload["file_path"]))
                        state = {
                            "mode": "file",
                            "file_path": file_path,
                            "tmp_path": file_path.parent
                            / f".ingest-{uuid4().hex}.tmp",
                            "writer": None,
                            "parquet_compression": parquet_compression,
                            "rows": 0,
                            "bytes": 0,
                        }
                        result = {}
                    elif op == "begin_partitioned":
                        if state is not None:
                            _close_state(state, commit=False)
                        state = _begin_partitioned_state(
                            envelope.payload,
                            parquet_compression,
                        )
                        result = {}
                    elif op == "batch":
                        if state is None or len(parts) < 2:
                            raise ValueError(
                                "ingest batch arrived without an active stream"
                            )
                        batch = decode_record_batch(parts[1])
                        if state["mode"] == "partitioned":
                            write_partitioned_batch(state, batch)
                            result = {"rows": state["rows"]}
                        else:
                            if state["writer"] is None:
                                state["writer"] = pq.ParquetWriter(
                                    state["tmp_path"],
                                    batch.schema,
                                    compression=pyarrow_compression(
                                        state["parquet_compression"]
                                    ),
                                )
                            state["writer"].write_batch(batch)
                            state["rows"] += int(batch.num_rows)
                            state["bytes"] += int(batch.nbytes)
                            result = {"rows": state["rows"]}
                    elif op == "finish":
                        if state is None:
                            raise ValueError("ingest finish without a stream")
                        if state["mode"] == "partitioned":
                            result = finish_partitioned_staging(state)
                            state = None
                        else:
                            if state["writer"] is None:
                                raise ValueError(
                                    "ingest stream contains no batches"
                                )
                            final_path = state["file_path"]
                            state["writer"].close()
                            state["writer"] = None
                            fsync_file(state["tmp_path"])
                            os.replace(state["tmp_path"], final_path)
                            fsync_directory(final_path.parent)
                            result = {
                                "rows": state["rows"],
                                "bytes": state["bytes"],
                                "file": final_path.name,
                            }
                            state = None
                    elif op == "abort":
                        if state is not None:
                            _close_state(state, commit=False)
                            state = None
                        result = {}
                    else:
                        raise ValueError(
                            f"unknown ingestion worker op: {op}"
                        )
                except Exception as exc:
                    if state is not None:
                        _close_state(state, commit=False)
                        state = None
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
        if state is not None:
            _close_state(state, commit=False)
        try:
            socket.close(linger=0)
        except Exception:
            pass
        try:
            context.term()
        except Exception:
            pass


def _close_state(state: dict, *, commit: bool) -> None:
    if state.get("mode") == "partitioned":
        if not commit:
            close_partitioned_staging(state)
        else:
            for info in state.get("writers", {}).values():
                writer = info.get("writer")
                if writer is not None:
                    try:
                        writer.close()
                    except Exception:
                        pass
        return
    writer = state.get("writer")
    if writer is not None:
        try:
            writer.close()
        except Exception:
            pass
    if not commit:
        try:
            Path(state["tmp_path"]).unlink(missing_ok=True)
        except Exception:
            pass


class IngestionWorkerClient:
    """Gateway-side direct client for one leased ingestion worker."""

    def __init__(self, endpoint: str, timeout_ms: int = 600_000) -> None:
        self.endpoint = str(endpoint)
        self.timeout_ms = int(timeout_ms)
        self._zmq = zmq.Context()
        self._socket = self._zmq.socket(zmq.REQ)
        self._socket.setsockopt(zmq.LINGER, 0)
        self._socket.setsockopt(zmq.RCVTIMEO, self.timeout_ms)
        self._socket.setsockopt(zmq.SNDTIMEO, self.timeout_ms)
        self._socket.connect(self.endpoint)

    def _request(self, op: str, payload: dict, binary: bytes | None = None) -> dict:
        request = encode_request(op, payload)
        header = json.dumps(request).encode("utf-8")
        if binary is None:
            self._socket.send(header)
        else:
            self._socket.send_multipart([header, binary])
        response = json.loads(self._socket.recv().decode("utf-8"))
        if not response.get("ok"):
            raise IngestionWorkerError(
                str(response.get("error") or "ingestion worker error")
            )
        return response

    def begin_file(self, file_path: str) -> dict:
        return self._request("begin", {"file_path": str(file_path)})

    def begin_partitioned(
        self,
        *,
        metadata: dict,
        database: str,
        schema: str,
        table: str,
        staging_dir: str,
        operation_id: str,
    ) -> dict:
        return self._request(
            "begin_partitioned",
            {
                "metadata": metadata,
                "database": database,
                "schema": schema,
                "table": table,
                "staging_dir": str(staging_dir),
                "operation_id": str(operation_id),
            },
        )

    def send_batch(self, batch) -> dict:
        return self._request(
            "batch",
            {},
            encode_record_batch(batch),
        )

    def finish(self) -> dict:
        return self._request("finish", {})

    def abort(self) -> None:
        try:
            self._socket.setsockopt(zmq.RCVTIMEO, 5000)
            self._socket.setsockopt(zmq.SNDTIMEO, 5000)
            self._request("abort", {})
        except Exception:
            pass

    def close(self) -> None:
        try:
            self._socket.close(linger=0)
        except Exception:
            pass
        try:
            self._zmq.term()
        except Exception:
            pass


class IngestionWorkerProcess:
    """Coordinator-side handle for the streaming ingestion worker."""

    def __init__(
        self,
        startup_timeout: float = 20.0,
        timeout_ms: int = 600_000,
        process_memory_mb: int = 0,
        parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
    ) -> None:
        self._context = mp.get_context("spawn")
        self._ready = self._context.Queue()
        compression = normalize_parquet_compression(parquet_compression)
        self._process = self._context.Process(
            target=_worker_main,
            args=(self._ready, compression),
            name="mdtpdb-ingest",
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

    def _request(self, op: str, payload: dict, binary: bytes | None = None) -> dict:
        request = encode_request(op, payload)
        header = json.dumps(request).encode("utf-8")
        if binary is None:
            self._socket.send(header)
        else:
            self._socket.send_multipart([header, binary])
        return json.loads(self._socket.recv().decode("utf-8"))

    def write_stream(self, file_path: str, batches) -> dict:
        with self._lock:
            try:
                response = self._request(
                    "begin",
                    {"file_path": str(file_path)},
                )
                if not response.get("ok"):
                    raise IngestionWorkerError(
                        str(response.get("error") or "ingestion worker error")
                    )
                for batch in batches:
                    response = self._request(
                        "batch",
                        {},
                        encode_record_batch(batch),
                    )
                    if not response.get("ok"):
                        raise IngestionWorkerError(
                            str(response.get("error") or "ingestion worker error")
                        )
                response = self._request("finish", {})
                if not response.get("ok"):
                    raise IngestionWorkerError(
                        str(response.get("error") or "ingestion worker error")
                    )
                return response
            except IngestionWorkerError:
                try:
                    self._request("abort", {})
                except Exception:
                    pass
                raise
            except zmq.Again as exc:
                self.close()
                raise IngestionWorkerError("ingestion worker timeout") from exc
            except Exception as exc:
                self.close()
                raise IngestionWorkerError(
                    f"ingestion worker request failed: {exc}"
                ) from exc

    def write_partitioned_stream(
        self,
        *,
        metadata: dict,
        database: str,
        schema: str,
        table: str,
        staging_dir: str,
        operation_id: str,
        batches,
    ) -> dict:
        with self._lock:
            try:
                response = self._request(
                    "begin_partitioned",
                    {
                        "metadata": metadata,
                        "database": database,
                        "schema": schema,
                        "table": table,
                        "staging_dir": str(staging_dir),
                        "operation_id": str(operation_id),
                    },
                )
                if not response.get("ok"):
                    raise IngestionWorkerError(
                        str(response.get("error") or "ingestion worker error")
                    )
                for batch in batches:
                    response = self._request(
                        "batch",
                        {},
                        encode_record_batch(batch),
                    )
                    if not response.get("ok"):
                        raise IngestionWorkerError(
                            str(response.get("error") or "ingestion worker error")
                        )
                response = self._request("finish", {})
                if not response.get("ok"):
                    raise IngestionWorkerError(
                        str(response.get("error") or "ingestion worker error")
                    )
                return response
            except IngestionWorkerError:
                try:
                    self._request("abort", {})
                except Exception:
                    pass
                raise
            except zmq.Again as exc:
                self.close()
                raise IngestionWorkerError("ingestion worker timeout") from exc
            except Exception as exc:
                self.close()
                raise IngestionWorkerError(
                    f"ingestion worker request failed: {exc}"
                ) from exc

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
