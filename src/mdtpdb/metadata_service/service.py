"""Metadata service process: published read model plus separate control and resolve channels."""

from __future__ import annotations

import multiprocessing as mp
import pickle
import threading

import zmq

from mdtpdb.core.process_job import ProcessJob
from mdtpdb.core.process_watchdog import start_parent_watchdog

from .client import MetadataServiceClient
from .read_model import MetadataReadModel
from .subset import build_query_metadata


class MetadataService:
    """REQ/REP metadata service.

    It can run in a thread (tests) or in a separate process
    (``MetadataServiceProcess``). Publication/control requests and query
    metadata resolution use separate REP sockets, so applying a catalog version
    cannot block metadata resolution on the same socket.
    """

    def __init__(self) -> None:
        self.context = zmq.Context()
        self.control_socket, self.control_endpoint = self._bind()
        self.resolve_socket, self.endpoint = self._bind()
        self.metadata = None
        self.version = 0
        self._read_model = MetadataReadModel()
        self._snapshot_lock = threading.Lock()
        self._stop = threading.Event()

    def _bind(self):
        socket = self.context.socket(zmq.REP)
        socket.setsockopt(zmq.LINGER, 0)
        socket.setsockopt(zmq.RCVTIMEO, 100)
        port = socket.bind_to_random_port("tcp://127.0.0.1")
        return socket, f"tcp://127.0.0.1:{port}"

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
            with self._snapshot_lock:
                self.metadata = metadata
                self.version = version
            return {"ok": True, "version": self.version}
        return {"ok": False, "error": f"unknown metadata operation: {op}"}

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
            )
        except Exception as exc:
            return {"ok": False, "error": f"metadata resolve failed: {exc}"}
        return {
            "ok": True,
            "version": version,
            "metadata": subset,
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
                request = pickle.loads(payload)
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
                socket.send(
                    pickle.dumps(
                        response,
                        protocol=pickle.HIGHEST_PROTOCOL,
                    )
                )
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


def _service_main(ready_queue) -> None:
    start_parent_watchdog()
    service = MetadataService()
    ready_queue.put((service.endpoint, service.control_endpoint))
    service.serve_forever()


class MetadataServiceProcess:
    """Parent-side handle for the separate metadata service process."""

    def __init__(self, startup_timeout: float = 20.0) -> None:
        self._context = mp.get_context("spawn")
        self._ready = self._context.Queue()
        self._process = self._context.Process(
            target=_service_main,
            args=(self._ready,),
            name="mdtpdb-metadata",
            daemon=True,
        )
        self._process.start()
        self._job = ProcessJob.attach(self._process)
        try:
            ready = self._ready.get(timeout=startup_timeout)
        except Exception:
            self._process.terminate()
            if self._job is not None:
                self._job.close()
            raise
        if isinstance(ready, tuple):
            self.endpoint, self.control_endpoint = ready
        else:
            self.endpoint = self.control_endpoint = ready

        self.client = MetadataServiceClient(
            self.endpoint,
            control_endpoint=self.control_endpoint,
        )

    def publish(self, metadata, version: int) -> None:
        self.client.publish(metadata, version)

    def apply_changes(self, version: int, changes: dict) -> None:
        self.client.apply_changes(version, changes)

    def close(self) -> None:
        try:
            self.client.stop()
        except Exception:
            pass
        try:
            self.client.close()
        except Exception:
            pass
        self._process.join(timeout=5)
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(timeout=5)
        if getattr(self, "_job", None) is not None:
            self._job.close()
            self._job = None

    # Backward-friendly alias.
    stop = close

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
