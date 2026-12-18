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
from mdtpdb.core.partitioning import (
    DATE_TYPES,
    TIMESTAMP_TYPES,
    canonical_value,
    find_partition,
    normalize_value,
    partition_plan,
    type_name,
)
from mdtpdb.core.process_job import ProcessJob
from mdtpdb.core.process_watchdog import start_parent_watchdog
from mdtpdb.core.sqltext import lookup_name
from mdtpdb.storage.files import fsync_directory, fsync_file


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


def _table_from_snapshot(metadata, database: str, schema: str, table: str):
    db = lookup_name(metadata.databases, database)
    schema_obj = lookup_name(db.schemas, schema) if db is not None else None
    found = (
        lookup_name(schema_obj.tables, table)
        if schema_obj is not None
        else None
    )
    if found is None:
        raise ValueError(
            f"table '{database}.{schema}.{table}' does not exist"
        )
    return found


def _partition_for_value(table, data_type: str, value, cache: dict):
    canonical = canonical_value(value, data_type)
    if canonical in cache:
        return cache[canonical]
    if value is None:
        raise ValueError(
            f"partition key '{table.partition_column}' cannot be NULL"
        )
    partition = find_partition(
        table.partitions,
        table.partition_strategy,
        data_type,
        value,
    )
    if partition is not None:
        result = (partition.name, None)
    else:
        if (
            table.partition_strategy != "range"
            or not table.partition_interval
            or type_name(data_type) not in DATE_TYPES | TIMESTAMP_TYPES
        ):
            raise ValueError(
                f"no partition for {table.partition_column}={canonical}"
            )
        entries = partition_plan(
            value,
            value,
            data_type,
            table.partition_interval,
            max_partitions=1,
        )
        if not entries:
            raise ValueError(
                f"no partition for {table.partition_column}={canonical}"
            )
        entry = entries[0]
        existing = next(
            (
                item
                for item in table.partitions
                if item.name.lower() == entry["name"].lower()
            ),
            None,
        )
        if existing is not None:
            if existing.state != "active":
                raise ValueError(
                    f"partition '{existing.name}' is not active"
                )
            result = (existing.name, None)
        else:
            result = (entry["name"], canonical)
    cache[canonical] = result
    return result


def _begin_partitioned_state(payload: dict) -> dict:
    metadata = decode_metadata(payload.get("metadata"))
    database = str(payload.get("database") or "")
    schema = str(payload.get("schema") or "")
    table_name = str(payload.get("table") or "")
    table = _table_from_snapshot(metadata, database, schema, table_name)
    if not table.partition_strategy:
        raise ValueError(
            f"table '{schema}.{table_name}' is not partitioned"
        )
    key_name = table.partition_column or ""
    key_index = next(
        (
            index
            for index, column in enumerate(table.columns)
            if column.name.lower() == key_name.lower()
        ),
        None,
    )
    if key_index is None:
        raise ValueError(
            f"partition column '{key_name}' does not exist"
        )
    staging_dir = Path(str(payload.get("staging_dir") or ""))
    staging_dir.mkdir(parents=True, exist_ok=True)
    operation_id = str(payload.get("operation_id") or uuid4().hex[:12])
    return {
        "mode": "partitioned",
        "table": table,
        "data_type": table.columns[key_index].data_type,
        "key_index": key_index,
        "key_name": key_name,
        "staging_dir": staging_dir,
        "operation_id": operation_id,
        "writers": {},
        "cache": {},
        "rows": 0,
        "bytes": 0,
    }


def _write_partitioned_batch(state: dict, batch: pa.RecordBatch) -> None:
    table = state["table"]
    values = batch.column(state["key_index"]).to_pylist()
    grouped: dict[str, list[int]] = {}
    keys: dict[str, str | None] = {}
    for index, value in enumerate(values):
        name, key = _partition_for_value(
            table,
            state["data_type"],
            value,
            state["cache"],
        )
        grouped.setdefault(name, []).append(index)
        keys[name] = key
    for partition_name, indices in grouped.items():
        info = state["writers"].get(partition_name)
        if info is None:
            file_name = (
                f"ingest-{state['operation_id']}-{partition_name}.parquet"
            )
            file_path = state["staging_dir"] / file_name
            info = {
                "writer": pq.ParquetWriter(file_path, batch.schema),
                "file_name": file_name,
                "file_path": file_path,
                "rows": 0,
                "key": keys[partition_name],
            }
            state["writers"][partition_name] = info
        subset = batch if len(indices) == batch.num_rows else batch.take(
            pa.array(indices, type=pa.int64())
        )
        info["writer"].write_batch(subset)
        info["rows"] += int(subset.num_rows)
        state["rows"] += int(subset.num_rows)
    state["bytes"] += int(batch.nbytes)


def _finish_partitioned_state(state: dict) -> dict:
    groups = []
    total_bytes = 0
    for partition_name, info in state["writers"].items():
        info["writer"].close()
        info["writer"] = None
        fsync_file(info["file_path"])
        total_bytes += info["file_path"].stat().st_size
        groups.append(
            {
                "partition": partition_name,
                "key": info["key"],
                "staged_files": [
                    {
                        "name": info["file_name"],
                        "path": str(info["file_path"]),
                    }
                ],
                "rows": info["rows"],
            }
        )
    fsync_directory(state["staging_dir"])
    return {
        "groups": groups,
        "rows": state["rows"],
        "bytes": total_bytes or state["bytes"],
    }


def _worker_main(ready_queue) -> None:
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
                            "rows": 0,
                            "bytes": 0,
                        }
                        result = {}
                    elif op == "begin_partitioned":
                        if state is not None:
                            _close_state(state, commit=False)
                        state = _begin_partitioned_state(envelope.payload)
                        result = {}
                    elif op == "batch":
                        if state is None or len(parts) < 2:
                            raise ValueError(
                                "ingest batch arrived without an active stream"
                            )
                        batch = decode_record_batch(parts[1])
                        if state["mode"] == "partitioned":
                            _write_partitioned_batch(state, batch)
                            result = {"rows": state["rows"]}
                        else:
                            if state["writer"] is None:
                                state["writer"] = pq.ParquetWriter(
                                    state["tmp_path"],
                                    batch.schema,
                                )
                            state["writer"].write_batch(batch)
                            state["rows"] += int(batch.num_rows)
                            state["bytes"] += int(batch.nbytes)
                            result = {"rows": state["rows"]}
                    elif op == "finish":
                        if state is None:
                            raise ValueError("ingest finish without a stream")
                        if state["mode"] == "partitioned":
                            result = _finish_partitioned_state(state)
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
        for info in state.get("writers", {}).values():
            writer = info.get("writer")
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass
        if not commit:
            for info in state.get("writers", {}).values():
                try:
                    Path(info["file_path"]).unlink(missing_ok=True)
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


class IngestionWorkerProcess:
    """Coordinator-side handle for the streaming ingestion worker."""

    def __init__(self, startup_timeout: float = 20.0, timeout_ms: int = 600_000) -> None:
        self._context = mp.get_context("spawn")
        self._ready = self._context.Queue()
        self._process = self._context.Process(
            target=_worker_main,
            args=(self._ready,),
            name="mdtpdb-ingest",
            daemon=True,
        )
        self._process.start()
        self._job = ProcessJob.attach(self._process)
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
