# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""ZeroMQ REQ client for the metadata service."""

from __future__ import annotations

import json
from typing import Any

import zmq

from mdtpdb.catalog.metadata.codec import encode_metadata

from .query_codec import decode_query_metadata


class MetadataServiceError(RuntimeError):
    """The metadata service is unavailable or rejected a request."""


class MetadataServiceClient:
    """REQ sockets for metadata resolution and optional publication control.

    Session workers only need the resolve endpoint. The coordinator passes a
    separate control endpoint for publish/apply requests so snapshot updates
    cannot block query metadata resolution.
    """

    def __init__(
        self,
        endpoint: str,
        timeout_ms: int = 30_000,
        *,
        control_endpoint: str | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.control_endpoint = control_endpoint or endpoint
        self.timeout_ms = timeout_ms
        self._closed = False
        self._context = None
        self._resolve_socket = None
        self._control_socket = None
        self._open()

    def _open(self) -> None:
        if self._closed:
            raise MetadataServiceError("metadata client is closed")
        self._context = zmq.Context()
        self._resolve_socket = self._connect(self.endpoint)
        self._control_socket = (
            self._resolve_socket
            if self.control_endpoint == self.endpoint
            else self._connect(self.control_endpoint)
        )

    def _reset(self) -> None:
        sockets = {
            socket
            for socket in (self._resolve_socket, self._control_socket)
            if socket is not None
        }
        for socket in sockets:
            try:
                socket.close(linger=0)
            except Exception:
                pass
        if self._context is not None:
            try:
                self._context.term()
            except Exception:
                pass
        self._context = None
        self._resolve_socket = None
        self._control_socket = None

    def _connect(self, endpoint: str):
        socket = self._context.socket(zmq.REQ)
        socket.setsockopt(zmq.LINGER, 0)
        socket.setsockopt(zmq.RCVTIMEO, self.timeout_ms)
        socket.setsockopt(zmq.SNDTIMEO, self.timeout_ms)
        socket.connect(endpoint)
        return socket

    def _call(
        self,
        request: dict[str, Any],
        *,
        control: bool = False,
    ) -> dict[str, Any]:
        if self._context is None:
            self._open()
        socket = self._control_socket if control else self._resolve_socket
        try:
            socket.send(json.dumps(request).encode("utf-8"))
            payload = socket.recv()
        except zmq.Again as exc:
            self._reset()
            raise MetadataServiceError("metadata service timeout") from exc
        except Exception as exc:
            self._reset()
            raise MetadataServiceError(
                f"metadata service request failed: {exc}"
            ) from exc

        try:
            response = json.loads(payload.decode("utf-8"))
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
            },
            control=True,
        )

    def apply_changes(self, version: int, changes: dict) -> None:
        self._call(
            {
                "op": "apply_changes",
                "version": int(version),
                "changes": changes,
            },
            control=True,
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
        metadata = response.get("metadata")
        return decode_query_metadata(metadata) if metadata is not None else None

    def stop(self) -> None:
        try:
            self._call({"op": "stop"}, control=True)
        except MetadataServiceError:
            pass

    def close(self) -> None:
        self._closed = True
        self._reset()
