"""Metadata service process: one REP socket, one published read-model snapshot."""

from __future__ import annotations

import multiprocessing as mp
import pickle
import threading

import zmq

from .client import MetadataServiceClient
from .read_model import MetadataReadModel
from .subset import build_query_metadata


class MetadataService:
    """REQ/REP metadata service.

    It can run in a thread (tests) or in a separate process
    (``MetadataServiceProcess``). A single REP socket handles both
    ``publish`` from the parent and ``resolve`` from session workers.
    """

    def __init__(self) -> None:
        self.context = zmq.Context()
        self.socket = self.context.socket(zmq.REP)
        self.socket.setsockopt(zmq.LINGER, 0)
        port = self.socket.bind_to_random_port("tcp://127.0.0.1")
        self.endpoint = f"tcp://127.0.0.1:{port}"
        self.metadata = None
        self.version = 0
        self._read_model = MetadataReadModel()
        self._stop = threading.Event()

    def _handle(self, request: dict) -> dict:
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
            self.metadata = metadata
            self.version = version
            return {"ok": True, "version": self.version}
        if op == "resolve":
            if self.metadata is None:
                return {"ok": False, "error": "metadata is not ready"}
            try:
                subset = build_query_metadata(
                    self.metadata,
                    str(request.get("sql") or ""),
                    database=request.get("database"),
                    schema=request.get("schema"),
                    user=request.get("user"),
                )
            except Exception as exc:
                return {"ok": False, "error": f"metadata resolve failed: {exc}"}
            return {
                "ok": True,
                "version": self.version,
                "metadata": subset,
            }
        return {"ok": False, "error": f"unknown metadata operation: {op}"}

    def serve_forever(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    payload = self.socket.recv()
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
                        response = self._handle(request)
                try:
                    self.socket.send(
                        pickle.dumps(
                            response,
                            protocol=pickle.HIGHEST_PROTOCOL,
                        )
                    )
                except zmq.ContextTerminated:
                    break
        finally:
            self.close()

    def close(self) -> None:
        try:
            self.socket.close(linger=0)
        except Exception:
            pass
        try:
            self.context.term()
        except Exception:
            pass


def _service_main(ready_queue) -> None:
    service = MetadataService()
    ready_queue.put(service.endpoint)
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
        try:
            self.endpoint = self._ready.get(timeout=startup_timeout)
        except Exception:
            self._process.terminate()
            raise

        self.client = MetadataServiceClient(self.endpoint)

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

    # Backward-friendly alias.
    stop = close

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
