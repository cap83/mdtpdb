# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Typed control messages for data-write worker transactions.

A catalog service sends a ``WriteJob`` to a data worker. The worker returns a
``PreparedWrite`` containing staged files and job-specific facts. The catalog
service validates the lease and manifest version and performs the final commit.
No catalog state is mutated by these messages.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .protocol import (
    CatalogProtocolError,
    RpcRequest,
    decode_request,
    encode_request,
)

JOB_OP = "job"
PREPARED_OP = "prepared"


@dataclass(frozen=True)
class WriteJob:
    operation_id: str
    kind: str
    lease_token: str
    catalog_version: int
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PreparedFile:
    name: str
    rows: int = 0
    file_bytes: int = 0
    partition: str | None = None


@dataclass(frozen=True)
class PreparedWrite:
    operation_id: str
    lease_token: str
    files: list[PreparedFile] = field(default_factory=list)
    payload: dict[str, Any] = field(default_factory=dict)


def _require_text(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CatalogProtocolError(f"{field_name} must be a non-empty string")
    return value


def _require_non_negative_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CatalogProtocolError(f"{field_name} must be a non-negative integer")
    return value


def _require_payload(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CatalogProtocolError("job payload must be an object")
    return value


def encode_job(job: WriteJob) -> dict[str, Any]:
    if not isinstance(job, WriteJob):
        raise CatalogProtocolError("WriteJob expected")
    return encode_request(
        JOB_OP,
        {
            "operation_id": _require_text(job.operation_id, "operation_id"),
            "kind": _require_text(job.kind, "kind"),
            "lease_token": _require_text(job.lease_token, "lease_token"),
            "catalog_version": _require_non_negative_int(
                job.catalog_version,
                "catalog_version",
            ),
            "payload": _require_payload(job.payload),
        },
    )


def decode_job(message: dict[str, Any]) -> tuple[RpcRequest, WriteJob]:
    request = decode_request(message)
    if request.op != JOB_OP:
        raise CatalogProtocolError(
            f"expected {JOB_OP!r} message, got {request.op!r}"
        )
    data = request.payload
    try:
        job = WriteJob(
            operation_id=_require_text(data["operation_id"], "operation_id"),
            kind=_require_text(data["kind"], "kind"),
            lease_token=_require_text(data["lease_token"], "lease_token"),
            catalog_version=_require_non_negative_int(
                data["catalog_version"],
                "catalog_version",
            ),
            payload=_require_payload(data["payload"]),
        )
    except KeyError as exc:
        raise CatalogProtocolError(
            f"missing job field: {exc.args[0]}"
        ) from exc
    return request, job


def encode_prepared(result: PreparedWrite) -> dict[str, Any]:
    if not isinstance(result, PreparedWrite):
        raise CatalogProtocolError("PreparedWrite expected")
    files = []
    for item in result.files:
        if not isinstance(item, PreparedFile):
            raise CatalogProtocolError("PreparedFile expected")
        files.append(
            {
                "name": _require_text(item.name, "file.name"),
                "rows": _require_non_negative_int(item.rows, "file.rows"),
                "file_bytes": _require_non_negative_int(
                    item.file_bytes,
                    "file.file_bytes",
                ),
                "partition": (
                    _require_text(item.partition, "file.partition")
                    if item.partition is not None
                    else None
                ),
            }
        )
    return encode_request(
        PREPARED_OP,
        {
            "operation_id": _require_text(
                result.operation_id,
                "operation_id",
            ),
            "lease_token": _require_text(
                result.lease_token,
                "lease_token",
            ),
            "files": files,
            "payload": _require_payload(result.payload),
        },
    )


def decode_prepared(message: dict[str, Any]) -> tuple[RpcRequest, PreparedWrite]:
    request = decode_request(message)
    if request.op != PREPARED_OP:
        raise CatalogProtocolError(
            f"expected {PREPARED_OP!r} message, got {request.op!r}"
        )
    data = request.payload
    try:
        raw_files = data["files"]
        operation_id = _require_text(data["operation_id"], "operation_id")
        lease_token = _require_text(data["lease_token"], "lease_token")
        payload = _require_payload(data["payload"])
    except KeyError as exc:
        raise CatalogProtocolError(
            f"missing prepared field: {exc.args[0]}"
        ) from exc
    if not isinstance(raw_files, list):
        raise CatalogProtocolError("prepared files must be a list")
    files = []
    for index, raw in enumerate(raw_files):
        if not isinstance(raw, dict):
            raise CatalogProtocolError(
                f"prepared file {index} must be an object"
            )
        try:
            files.append(
                PreparedFile(
                    name=_require_text(raw["name"], "file.name"),
                    rows=_require_non_negative_int(raw["rows"], "file.rows"),
                    file_bytes=_require_non_negative_int(
                        raw["file_bytes"],
                        "file.file_bytes",
                    ),
                    partition=(
                        _require_text(raw["partition"], "file.partition")
                        if raw.get("partition") is not None
                        else None
                    ),
                )
            )
        except KeyError as exc:
            raise CatalogProtocolError(
                f"missing prepared file field: {exc.args[0]}"
            ) from exc
    return request, PreparedWrite(
        operation_id=operation_id,
        lease_token=lease_token,
        files=files,
        payload=payload,
    )


__all__ = [
    "JOB_OP",
    "PREPARED_OP",
    "PreparedFile",
    "PreparedWrite",
    "WriteJob",
    "decode_job",
    "decode_prepared",
    "encode_job",
    "encode_prepared",
]
