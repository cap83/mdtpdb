"""ZeroMQ REQ client for the metadata service."""

from __future__ import annotations

import pickle
from typing import Any

import zmq

from mdtpdb.catalog.metadata_codec import encode_metadata


class MetadataServiceError(RuntimeError):
    """The metadata service is unavailable or rejected a request."""


class MetadataServiceClient:
    """One REQ socket per session worker (and one in the parent)."""

    def __init__(self, endpoint: str, timeout_ms: int = 30_000) -> None:
        self.endpoint = endpoint
        self.timeout_ms = timeout_ms
        self._context = zmq.Context()
        self._socket = self._connect()

    def _connect(self):
        socket = self._context.socket(zmq.REQ)
        socket.setsockopt(zmq.LINGER, 0)
        socket.setsockopt(zmq.RCVTIMEO, self.timeout_ms)
        socket.setsockopt(zmq.SNDTIMEO, self.timeout_ms)
        socket.connect(self.endpoint)
        return socket

    def _call(self, request: dict[str, Any]) -> dict[str, Any]:
        try:
            self._socket.send(pickle.dumps(request, protocol=pickle.HIGHEST_PROTOCOL))
            payload = self._socket.recv()
        except zmq.Again as exc:
            self.close()
            raise MetadataServiceError(
                "metadata service timeout"
            ) from exc
        except Exception as exc:
            self.close()
            raise MetadataServiceError(
                f"metadata service request failed: {exc}"
            ) from exc

        try:
            response = pickle.loads(payload)
        except Exception as exc:
            raise MetadataServiceError(
                f"invalid metadata service response: {exc}"
            ) from exc

        if not isinstance(response, dict):
            raise MetadataServiceError("invalid metadata service response")
        if not response.get("ok"):
            raise MetadataServiceError(
                str(response.get("error") or "metadata service error")
            )
        return response

    def publish(self, metadata, version: int) -> None:
        try:
            snapshot = encode_metadata(metadata)
        except Exception as exc:
            raise MetadataServiceError(
                f"invalid metadata snapshot: {exc}"
            ) from exc
        self._call(
            {
                "op": "publish",
                "snapshot": snapshot,
                "version": int(version),
            }
        )

    def apply_changes(self, version: int, changes: dict) -> None:
        self._call(
            {
                "op": "apply_changes",
                "version": int(version),
                "changes": changes,
            }
        )

    def resolve(
        self,
        sql: str,
        *,
        user: str | None,
        database: str | None,
        schema: str | None,
    ):
        response = self._call(
            {
                "op": "resolve",
                "sql": sql,
                "user": user,
                "database": database,
                "schema": schema,
            }
        )
        return response.get("metadata")

    def stop(self) -> None:
        try:
            self._call({"op": "stop"})
        except MetadataServiceError:
            pass

    def close(self) -> None:
        try:
            self._socket.close(linger=0)
        except Exception:
            pass
        try:
            self._context.term()
        except Exception:
            pass
