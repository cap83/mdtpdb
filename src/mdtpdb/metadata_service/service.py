# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Metadata service process: published read model plus separate control and resolve channels."""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import threading
from pathlib import Path

import zmq

from mdtpdb.catalog.metadata.codec import encode_metadata
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.net import free_tcp_port
from mdtpdb.runtime.process_job import ProcessJob
from mdtpdb.runtime.process_watchdog import start_parent_watchdog

from .client import MetadataServiceClient
from .query_codec import encode_query_metadata
from .query_index import QueryMetadataIndex, build_query_metadata_index
from .read_model import MetadataReadModel
from .subset import build_query_metadata


class MetadataService:
    """REQ/REP metadata service.

    It can run in a thread (tests) or in a separate process
    (``MetadataServiceProcess``). Publication/control requests and query
    metadata resolution use separate REP sockets, so applying a catalog version
    cannot block metadata resolution on the same socket.
    """

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        control_endpoint: str | None = None,
        state_path: str | Path | None = None,
    ) -> None:
        self.context = zmq.Context()
        self.control_socket, self.control_endpoint = self._bind(
            control_endpoint
        )
        self.resolve_socket, self.endpoint = self._bind(endpoint)
        self.metadata = None
        self.version = 0
        self._read_model = MetadataReadModel()
        self._snapshot_lock = threading.Lock()
        self._index_lock = threading.Lock()
        self._query_index: QueryMetadataIndex | None = None
        self._query_index_source = None
        self._stop = threading.Event()
        self._state_path = Path(state_path) if state_path else None
        self._load_state()

    def _bind(self, endpoint: str | None = None):
        socket = self.context.socket(zmq.REP)
        socket.setsockopt(zmq.LINGER, 0)
        socket.setsockopt(zmq.RCVTIMEO, 100)
        if endpoint:
            socket.bind(endpoint)
            return socket, endpoint
        port = socket.bind_to_random_port("tcp://127.0.0.1")
        return socket, f"tcp://127.0.0.1:{port}"

    def _load_state(self) -> None:
        if self._state_path is None or not self._state_path.exists():
            return
        try:
            payload = json.loads(
                self._state_path.read_text(encoding="utf-8")
            )
            metadata = self._read_model.load_snapshot(payload["snapshot"])
            version = int(payload["version"])
        except Exception:
            log.exception(
                "metadata: cannot load persisted state from '%s'",
                self._state_path,
            )
            return
        self.metadata = metadata
        self.version = version

    def _persist_state(self, metadata, version: int) -> None:
        if self._state_path is None:
            return
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self._state_path.with_suffix(
            self._state_path.suffix + ".tmp"
        )
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(
                {
                    "protocol": 1,
                    "version": int(version),
                    "snapshot": encode_metadata(metadata),
                },
                handle,
            )
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, self._state_path)

    def _handle_control(self, request: dict) -> dict:
        op = request.get("op")
        if op == "stop":
            self._stop.set()
            return {"ok": True}
        if op == "publish":
            version = int(request.get("version") or 0)
            if self.metadata is not None and version < self.version:
                return {
                    "ok": False,
                    "error": (
                        "metadata snapshot version "
                        f"{version} is older than {self.version}"
                    ),
                }
            try:
                metadata = self._read_model.load_snapshot(
                    request.get("snapshot")
                )
            except Exception as exc:
                return {
                    "ok": False,
                    "error": f"invalid metadata snapshot: {exc}",
                }
            try:
                self._persist_state(metadata, version)
            except Exception as exc:
                return {
                    "ok": False,
                    "error": f"cannot persist metadata snapshot: {exc}",
                }
            with self._snapshot_lock:
                self.metadata = metadata
                self.version = version
            return {"ok": True, "version": self.version}
        if op == "apply_changes":
            version = int(request.get("version") or 0)
            if self.metadata is None:
                return {"ok": False, "error": "metadata is not ready"}
            if version == self.version:
                return {"ok": True, "version": self.version}
            if version != self.version + 1:
                return {
                    "ok": False,
                    "error": (
                        "metadata version gap: "
                        f"expected {self.version + 1}, got {version}"
                    ),
                }
            try:
                metadata = self._read_model.apply_change_set(
                    request.get("changes")
                )
            except Exception as exc:
                return {
                    "ok": False,
                    "error": f"invalid metadata change set: {exc}",
                }
            try:
                self._persist_state(metadata, version)
            except Exception as exc:
                return {
                    "ok": False,
                    "error": f"cannot persist metadata change set: {exc}",
                }
            with self._snapshot_lock:
                self.metadata = metadata
                self.version = version
            return {"ok": True, "version": self.version}
        return {"ok": False, "error": f"unknown metadata operation: {op}"}

    def _query_index_for(self, metadata) -> QueryMetadataIndex:
        """Return the lookup index for this snapshot, building it once."""

        if (
            self._query_index is not None
            and self._query_index_source is metadata
        ):
            return self._query_index
        with self._index_lock:
            if (
                self._query_index is None
                or self._query_index_source is not metadata
            ):
                self._query_index = build_query_metadata_index(metadata)
                self._query_index_source = metadata
            return self._query_index

    def _handle_resolve(self, request: dict) -> dict:
        if request.get("op") != "resolve":
            return {
                "ok": False,
                "error": "resolve channel accepts only metadata resolve requests",
            }
        with self._snapshot_lock:
            metadata = self.metadata
            version = self.version
        if metadata is None:
            return {"ok": False, "error": "metadata is not ready"}
        try:
            subset = build_query_metadata(
                metadata,
                str(request.get("sql") or ""),
                database=request.get("database"),
                schema=request.get("schema"),
                user=request.get("user"),
                index=self._query_index_for(metadata),
            )
        except Exception as exc:
            return {"ok": False, "error": f"metadata resolve failed: {exc}"}
        return {
            "ok": True,
            "version": version,
            "metadata": encode_query_metadata(subset),
        }

    def _handle(self, request: dict) -> dict:
        """Route a request for in-process tests or simple callers."""
        if request.get("op") == "resolve":
            return self._handle_resolve(request)
        return self._handle_control(request)

    def _serve_socket(self, socket, handler) -> None:
        while not self._stop.is_set():
            try:
                payload = socket.recv()
            except zmq.Again:
                continue
            except zmq.ContextTerminated:
                break
            try:
                request = json.loads(payload.decode("utf-8"))
            except Exception as exc:
                response = {
                    "ok": False,
                    "error": f"invalid metadata request: {exc}",
                }
            else:
                if not isinstance(request, dict):
                    response = {
                        "ok": False,
                        "error": "metadata request must be a dict",
                    }
                else:
                    response = handler(request)
            try:
                socket.send(json.dumps(response).encode("utf-8"))
            except zmq.ContextTerminated:
                break

    def serve_forever(self) -> None:
        control_thread = threading.Thread(
            target=self._serve_socket,
            args=(self.control_socket, self._handle_control),
            name="metadata-control",
            daemon=True,
        )
        resolve_thread = threading.Thread(
            target=self._serve_socket,
            args=(self.resolve_socket, self._handle_resolve),
            name="metadata-resolve",
            daemon=True,
        )
        control_thread.start()
        resolve_thread.start()
        try:
            control_thread.join()
            resolve_thread.join()
        finally:
            self.close()

    def close(self) -> None:
        for socket in (self.control_socket, self.resolve_socket):
            try:
                socket.close(linger=0)
            except Exception:
                pass
        try:
            self.context.term()
        except Exception:
            pass


def _service_main(
    ready_queue,
    endpoint: str,
    control_endpoint: str,
    state_path: str | None,
) -> None:
    start_parent_watchdog()
    try:
        service = MetadataService(
            endpoint=endpoint,
            control_endpoint=control_endpoint,
            state_path=state_path,
        )
    except BaseException as exc:
        try:
            ready_queue.put(("error", str(exc)))
        except Exception:
            pass
        return
    ready_queue.put(("ok", (service.endpoint, service.control_endpoint)))
    service.serve_forever()


class MetadataServiceProcess:
    """Parent-side handle for the supervised metadata service child."""

    def __init__(
        self,
        startup_timeout: float = 20.0,
        state_path: str | None = None,
        restart_delay: float = 0.5,
    ) -> None:
        self._context = mp.get_context("spawn")
        resolve_port = free_tcp_port()
        control_port = free_tcp_port()
        while control_port == resolve_port:
            control_port = free_tcp_port()
        self.endpoint = f"tcp://127.0.0.1:{resolve_port}"
        self.control_endpoint = f"tcp://127.0.0.1:{control_port}"
        self._startup_timeout = float(startup_timeout)
        self._restart_delay = max(0.05, float(restart_delay))
        self._state_path = str(state_path) if state_path else None
        self._stop_requested = threading.Event()
        self._state_lock = threading.RLock()
        self._process = None
        self._job = None
        self._launch()
        self.client = MetadataServiceClient(
            self.endpoint,
            control_endpoint=self.control_endpoint,
        )
        self._supervisor_thread = threading.Thread(
            target=self._supervise,
            name="mdtpdb-metadata-supervisor",
            daemon=True,
        )
        self._supervisor_thread.start()

    def _launch(self) -> None:
        with self._state_lock:
            if self._stop_requested.is_set():
                return
            ready = self._context.Queue()
            process = self._context.Process(
                target=_service_main,
                args=(
                    ready,
                    self.endpoint,
                    self.control_endpoint,
                    self._state_path,
                ),
                name="mdtpdb-metadata",
                daemon=True,
            )
            process.start()
            job = ProcessJob.attach(process)
            try:
                status, value = ready.get(timeout=self._startup_timeout)
            except Exception as exc:
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                raise RuntimeError("metadata service did not start") from exc
            if status != "ok":
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                raise RuntimeError(
                    f"Cannot start metadata service: {value}"
                )
            if self._stop_requested.is_set():
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                return
            self._process = process
            self._job = job

    def _current_process(self):
        with self._state_lock:
            return self._process

    def _discard_current(self) -> None:
        with self._state_lock:
            process = self._process
            job = self._job
            self._process = None
            self._job = None
        if process is not None and process.is_alive():
            process.terminate()
            process.join(timeout=5)
        elif process is not None:
            process.join(timeout=1)
        if job is not None:
            job.close()

    def _supervise(self) -> None:
        while not self._stop_requested.is_set():
            process = self._current_process()
            if process is None:
                try:
                    self._launch()
                except Exception:
                    log.exception(
                        "metadata service: restart failed; retrying"
                    )
                    if self._stop_requested.wait(self._restart_delay):
                        break
                    continue
                process = self._current_process()
                if process is None:
                    if self._stop_requested.wait(self._restart_delay):
                        break
                    continue
            process.join()
            if self._stop_requested.is_set():
                break
            log.warning(
                "metadata service exited unexpectedly; restarting"
            )
            self._discard_current()
            if self._stop_requested.wait(self._restart_delay):
                break

    def publish(self, metadata, version: int) -> None:
        self.client.publish(metadata, version)

    def apply_changes(self, version: int, changes: dict) -> None:
        self.client.apply_changes(version, changes)

    def close(self) -> None:
        self._stop_requested.set()
        process = self._current_process()
        client = getattr(self, "client", None)
        if process is not None and process.is_alive() and client is not None:
            try:
                client.stop()
            except Exception:
                pass
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        self._discard_current()
        thread = getattr(self, "_supervisor_thread", None)
        if thread is not None:
            thread.join(timeout=5)

    # Backward-friendly alias.
    stop = close

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
