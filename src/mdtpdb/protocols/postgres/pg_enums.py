# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL result annotation for catalog ENUM types."""

from __future__ import annotations

import pyarrow as pa

from mdtpdb.catalog.enum_types import enum_labels_from_type, find_enum_ref


def enum_field_markers(description, enum_refs, *, database_name=None) -> dict:
    markers: dict[int, dict[bytes, bytes]] = {}
    for index, entry in enumerate(description):
        data_type = entry[1]
        parsed = enum_labels_from_type(data_type)
        if parsed is None:
            continue
        ref = find_enum_ref(
            enum_refs,
            parsed[0],
            database_name=database_name,
        )
        if ref is None:
            continue
        metadata = {
            b"mdtpdb.pg_enum_oid": str(ref.oid).encode("ascii"),
            b"mdtpdb.pg_enum_name": ref.name.encode("utf-8"),
            b"mdtpdb.pg_enum_schema": ref.schema_name.encode("utf-8"),
        }
        if parsed[1]:
            metadata[b"mdtpdb.pg_enum_array_oid"] = str(
                ref.array_oid
            ).encode("ascii")
        markers[index] = metadata
    return markers


def annotate_enum_schema(schema: pa.Schema, markers: dict) -> pa.Schema:
    if not markers:
        return schema
    fields = []
    for index, field in enumerate(schema):
        extra = markers.get(index)
        if not extra:
            fields.append(field)
            continue
        metadata = dict(field.metadata or {})
        metadata.update(extra)
        fields.append(field.with_metadata(metadata))
    return pa.schema(fields, metadata=schema.metadata)


def annotate_enum_batch(batch: pa.RecordBatch, markers: dict) -> pa.RecordBatch:
    if not markers:
        return batch
    return pa.RecordBatch.from_arrays(
        batch.columns,
        schema=annotate_enum_schema(batch.schema, markers),
    )
