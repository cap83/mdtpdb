# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
PG wire compatibility for nested Arrow types.

riffq maps Arrow lists to text (PG array literal) but does not support
STRUCT/MAP and returns NULL for them. Convert nested values to JSON text so
clients receive the data instead of losing it. Flight is unaffected and still
returns native Arrow values.
"""

import json

import pyarrow as pa

from mdtpdb.protocols.postgres.pg_arrays import (
    PG_ARRAY_METADATA_KEY,
    array_type_from_arrow_element,
)


def _array_marker(field: pa.Field) -> str | None:
    raw = (field.metadata or {}).get(PG_ARRAY_METADATA_KEY)
    if isinstance(raw, bytes):
        return raw.decode("ascii", errors="ignore")
    if raw is not None:
        return str(raw)
    if _is_list(field.type):
        array = array_type_from_arrow_element(field.type.value_type)
        if array is not None:
            return array.marker
    return None


def _with_array_marker(field: pa.Field, marker: str | None) -> pa.Field:
    if not marker:
        return field
    encoded = marker.encode("ascii")
    metadata = dict(field.metadata or {})
    if metadata.get(PG_ARRAY_METADATA_KEY) == encoded:
        return field
    metadata[PG_ARRAY_METADATA_KEY] = encoded
    return field.with_metadata(metadata)


def _is_list(data_type) -> bool:
    return (
        pa.types.is_list(data_type)
        or pa.types.is_large_list(data_type)
        or pa.types.is_fixed_size_list(data_type)
    )


def _is_json_complex(data_type) -> bool:
    return pa.types.is_struct(data_type) or pa.types.is_map(data_type)


def _contains_json_complex(data_type) -> bool:
    if _is_json_complex(data_type):
        return True
    if _is_list(data_type):
        return _contains_json_complex(data_type.value_type)
    return False


def _needs_json(data_type) -> bool:
    """Whether a top-level value is represented as one PostgreSQL JSON."""

    return _is_json_complex(data_type)


def _needs_json_array(data_type) -> bool:
    """Whether a list contains MAP/STRUCT leaves and maps to json[]."""

    return _is_list(data_type) and _contains_json_complex(data_type)


def _has_nested_list(data_type) -> bool:
    if not _is_list(data_type):
        return False
    value_type = data_type.value_type
    return _is_list(value_type) or _has_nested_list(value_type)


def _needs_text_array(data_type) -> bool:
    """Convert one-dimensional primitive lists to string elements for riffq.

    Nested lists keep their Arrow shape: the PG encoder renders the complete
    multidimensional array literal (including element quoting and NULLs).
    JSON composites (STRUCT/MAP) are handled separately as json[].
    """
    if not _is_list(data_type):
        return False

    if _contains_json_complex(data_type) or _has_nested_list(data_type):
        return False

    return not (
        pa.types.is_string(data_type.value_type)
        or pa.types.is_large_string(data_type.value_type)
    )


def _json_array_type(data_type):
    """Arrow type for a LIST containing MAP/STRUCT values: JSON string leaves."""

    if _is_list(data_type):
        return pa.list_(_json_array_type(data_type.value_type))
    if _is_json_complex(data_type):
        return pa.string()
    return data_type


def _json_array_value(value, data_type):
    """Convert list leaves to JSON strings while preserving list shape/null."""

    if value is None:
        return None
    if _is_list(data_type):
        return [
            _json_array_value(item, data_type.value_type)
            for item in value
        ]
    if _is_json_complex(data_type):
        return _json_value(value, data_type)
    return value


def _string_value(value, data_type):
    if value is None:
        return None
    if pa.types.is_boolean(data_type):
        return "true" if value else "false"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "\\x" + bytes(value).hex()
    return str(value)


def _to_json_value(value, data_type):
    """Recursively convert Arrow nested values into JSON-serializable ones."""
    if value is None:
        return None

    if pa.types.is_map(data_type):
        if isinstance(value, dict):
            items = value.items()
        else:
            items = value
        return {
            str(key): _to_json_value(item, data_type.item_type)
            for key, item in items
        }

    if pa.types.is_struct(data_type):
        return {
            field.name: _to_json_value(value.get(field.name), field.type)
            for field in data_type
        }

    if (
        pa.types.is_list(data_type)
        or pa.types.is_large_list(data_type)
        or pa.types.is_fixed_size_list(data_type)
    ):
        return [
            _to_json_value(item, data_type.value_type) for item in value
        ]

    return value


def _json_value(value, data_type):
    if value is None:
        return None

    return json.dumps(
        _to_json_value(value, data_type),
        ensure_ascii=False,
        default=str,
    )


def _contains_dictionary(data_type) -> bool:
    if pa.types.is_dictionary(data_type):
        return True
    if _is_list(data_type):
        return _contains_dictionary(data_type.value_type)
    if pa.types.is_struct(data_type):
        return any(_contains_dictionary(field.type) for field in data_type)
    if pa.types.is_map(data_type):
        return _contains_dictionary(data_type.key_type) or _contains_dictionary(
            data_type.item_type
        )
    return False


def _materialized_dictionary_type(data_type):
    if pa.types.is_dictionary(data_type):
        return pa.string()
    if pa.types.is_list(data_type):
        return pa.list_(_materialized_dictionary_type(data_type.value_type))
    if pa.types.is_large_list(data_type):
        return pa.large_list(
            _materialized_dictionary_type(data_type.value_type)
        )
    if pa.types.is_fixed_size_list(data_type):
        return pa.list_(
            pa.field(
                _materialized_dictionary_type(data_type.value_type),
                name=data_type.value_field.name,
            ),
            data_type.list_size,
        )
    if pa.types.is_struct(data_type):
        return pa.struct(
            [
                field.with_type(
                    _materialized_dictionary_type(field.type)
                )
                for field in data_type
            ]
        )
    if pa.types.is_map(data_type):
        return pa.map_(
            data_type.key_type,
            _materialized_dictionary_type(data_type.item_type),
        )
    return data_type


def materialize_dictionaries(batch: pa.RecordBatch) -> pa.RecordBatch:
    """Replace Arrow dictionary columns (including nested ENUM arrays) with strings.

    The shared-memory IPC stream used by session workers does not carry the
    dictionary batches that a dictionary-column schema advertises, so DuckDB
    ENUM results fail before they reach the PG encoder. Materializing them in
    the worker also gives Flight clients a usable value instead of an IPC
    error. Nested dictionaries (for example ``ENUM[]``) need the same
    treatment because Arrow IPC carries dictionary batches only at top level.
    """
    if not any(_contains_dictionary(field.type) for field in batch.schema):
        return batch

    fields = []
    arrays = []
    for field, column in zip(batch.schema, batch.columns):
        if _contains_dictionary(field.type):
            target = _materialized_dictionary_type(field.type)
            fields.append(field.with_type(target))
            arrays.append(pa.array(column.to_pylist(), type=target))
        else:
            fields.append(field)
            arrays.append(column)
    return pa.RecordBatch.from_arrays(arrays, schema=pa.schema(fields))


JSON_EXTENSION_NAME = b"arrow.json"


def _json_field(field: pa.Field) -> pa.Field:
    metadata = dict(field.metadata or {})
    metadata[b"ARROW:extension:name"] = JSON_EXTENSION_NAME
    return field.with_metadata(metadata)


def _json_object_field(field: pa.Field) -> pa.Field:
    """A top-level MAP/STRUCT becomes one PostgreSQL json value."""

    metadata = dict(field.metadata or {})
    metadata.pop(PG_ARRAY_METADATA_KEY, None)
    metadata[b"ARROW:extension:name"] = JSON_EXTENSION_NAME
    return field.with_type(pa.string()).with_metadata(metadata)


def _json_array_field(field: pa.Field) -> pa.Field:
    """A LIST of MAP/STRUCT becomes PostgreSQL json[]."""

    metadata = dict(field.metadata or {})
    metadata[PG_ARRAY_METADATA_KEY] = b"json"
    return field.with_type(_json_array_type(field.type)).with_metadata(
        metadata
    )


def annotate_json_schema(
    schema: pa.Schema, indices: set[int]
) -> pa.Schema:
    """Mark DuckDB JSON columns with Arrow's standard JSON extension."""
    if not indices:
        return schema
    fields = [
        _json_field(field) if index in indices else field
        for index, field in enumerate(schema)
    ]
    return pa.schema(fields)


def annotate_json_batch(
    batch: pa.RecordBatch, indices: set[int]
) -> pa.RecordBatch:
    if not indices:
        return batch
    return pa.RecordBatch.from_arrays(
        batch.columns,
        schema=annotate_json_schema(batch.schema, indices),
    )


TIMETZ_EXTENSION_NAME = b"mdtpdb.timetz"


def annotate_timetz_schema(schema: pa.Schema, indices: set[int]) -> pa.Schema:
    """Mark materialized TIMETZ columns for the PG timetz OID mapping."""
    if not indices:
        return schema
    fields = []
    for index, field in enumerate(schema):
        if index in indices:
            metadata = dict(field.metadata or {})
            metadata[b"ARROW:extension:name"] = TIMETZ_EXTENSION_NAME
            field = field.with_metadata(metadata)
        fields.append(field)
    return pa.schema(fields)


def annotate_timetz_batch(
    batch: pa.RecordBatch, indices: set[int]
) -> pa.RecordBatch:
    if not indices:
        return batch
    return pa.RecordBatch.from_arrays(
        batch.columns,
        schema=annotate_timetz_schema(batch.schema, indices),
    )


UUID_EXTENSION_NAME = b"mdtpdb.uuid"
BIT_EXTENSION_NAME = b"mdtpdb.bit"


def annotate_extension_schema(
    schema: pa.Schema, markers: dict[int, bytes]
) -> pa.Schema:
    """Attach per-field Arrow extension names."""

    if not markers:
        return schema
    fields = []
    for index, field in enumerate(schema):
        marker = markers.get(index)
        if marker is not None:
            metadata = dict(field.metadata or {})
            metadata[b"ARROW:extension:name"] = marker
            field = field.with_metadata(metadata)
        fields.append(field)
    return pa.schema(fields, metadata=schema.metadata)


def annotate_extension_batch(
    batch: pa.RecordBatch, markers: dict[int, bytes]
) -> pa.RecordBatch:
    if not markers:
        return batch
    return pa.RecordBatch.from_arrays(
        batch.columns,
        schema=annotate_extension_schema(batch.schema, markers),
    )


def _mark_extension(
    schema: pa.Schema, indices: set[int], marker: bytes
) -> pa.Schema:
    if not indices:
        return schema
    fields = []
    for index, field in enumerate(schema):
        if index in indices:
            metadata = dict(field.metadata or {})
            metadata[b"ARROW:extension:name"] = marker
            field = field.with_metadata(metadata)
        fields.append(field)
    return pa.schema(fields)


def annotate_uuid_schema(schema: pa.Schema, indices: set[int]) -> pa.Schema:
    return _mark_extension(schema, indices, UUID_EXTENSION_NAME)


def annotate_uuid_batch(
    batch: pa.RecordBatch, indices: set[int]
) -> pa.RecordBatch:
    if not indices:
        return batch
    return pa.RecordBatch.from_arrays(
        batch.columns, schema=annotate_uuid_schema(batch.schema, indices)
    )


def annotate_bit_schema(schema: pa.Schema, indices: set[int]) -> pa.Schema:
    return _mark_extension(schema, indices, BIT_EXTENSION_NAME)


def annotate_bit_batch(
    batch: pa.RecordBatch, indices: set[int]
) -> pa.RecordBatch:
    if not indices:
        return batch
    return pa.RecordBatch.from_arrays(
        batch.columns, schema=annotate_bit_schema(batch.schema, indices)
    )


def annotate_pg_array_schema(
    schema: pa.Schema,
    markers: dict[int, str],
) -> pa.Schema:
    """Attach the PG array marker to selected top-level fields."""
    if not markers:
        return schema
    fields = []
    for index, field in enumerate(schema):
        marker = markers.get(index)
        fields.append(
            _with_array_marker(field, marker) if marker else field
        )
    return pa.schema(fields, metadata=schema.metadata)


def annotate_pg_array_batch(
    batch: pa.RecordBatch,
    markers: dict[int, str],
) -> pa.RecordBatch:
    if not markers:
        return batch
    return pa.RecordBatch.from_arrays(
        batch.columns,
        schema=annotate_pg_array_schema(batch.schema, markers),
    )


def normalize_schema_for_pg(schema: pa.Schema) -> pa.Schema:
    """Return the PG-facing schema after nested/dictionary normalization."""
    fields = []
    for field in schema:
        if pa.types.is_dictionary(field.type):
            fields.append(field.with_type(pa.string()))
        elif _needs_json(field.type):
            fields.append(_json_object_field(field))
        elif _needs_json_array(field.type):
            fields.append(_json_array_field(field))
        elif _needs_text_array(field.type):
            marker = _array_marker(field)
            fields.append(
                _with_array_marker(
                    field.with_type(pa.list_(pa.string())),
                    marker,
                )
            )
        else:
            marker = _array_marker(field) if _is_list(field.type) else None
            fields.append(_with_array_marker(field, marker))
    return pa.schema(fields)


def normalize_batch_for_pg(batch: pa.RecordBatch) -> pa.RecordBatch:
    """Normalize one batch; unlike normalize_for_pg it never combines chunks."""
    fields = []
    arrays = []
    changed = False

    for field, column in zip(batch.schema, batch.columns):
        if pa.types.is_dictionary(field.type):
            values = [
                None if value is None else str(value)
                for value in column.to_pylist()
            ]
            arrays.append(pa.array(values, pa.string()))
            fields.append(field.with_type(pa.string()))
            changed = True
        elif _needs_json(field.type):
            values = [
                _json_value(value, field.type) for value in column.to_pylist()
            ]
            arrays.append(pa.array(values, pa.string()))
            fields.append(_json_object_field(field))
            changed = True
        elif _needs_json_array(field.type):
            values = [
                _json_array_value(value, field.type)
                for value in column.to_pylist()
            ]
            arrays.append(pa.array(values, _json_array_type(field.type)))
            fields.append(_json_array_field(field))
            changed = True
        elif _needs_text_array(field.type):
            element_type = field.type.value_type
            values = [
                None
                if value is None
                else [_string_value(item, element_type) for item in value]
                for value in column.to_pylist()
            ]
            arrays.append(pa.array(values, pa.list_(pa.string())))
            fields.append(
                _with_array_marker(
                    field.with_type(pa.list_(pa.string())),
                    _array_marker(field),
                )
            )
            changed = True
        else:
            marker = _array_marker(field) if _is_list(field.type) else None
            new_field = _with_array_marker(field, marker)
            arrays.append(column)
            fields.append(new_field)
            if (
                new_field.type != field.type
                or (new_field.metadata or {}) != (field.metadata or {})
            ):
                changed = True

    if not changed:
        return batch
    return pa.RecordBatch.from_arrays(arrays, schema=pa.schema(fields, metadata=batch.schema.metadata))


def normalize_for_pg(table: pa.Table) -> pa.Table:
    """Replace nested columns with JSON strings that riffq can serialize."""
    arrays = []
    fields = []
    changed = False

    for field, column in zip(table.schema, table.columns):
        if pa.types.is_dictionary(field.type):
            # DuckDB ENUM arrives as an Arrow dictionary. riffq's IPC stream
            # does not carry the dictionary batch expected by the PG encoder;
            # materialize the values as plain strings instead of failing the
            # whole query.
            values = [
                None if value is None else str(value)
                for value in column.to_pylist()
            ]
            arrays.append(pa.array(values, pa.string()))
            fields.append(field.with_type(pa.string()))
            changed = True
        elif _needs_json(field.type):
            values = [
                _json_value(value, field.type) for value in column.to_pylist()
            ]
            arrays.append(pa.array(values, pa.string()))
            fields.append(_json_object_field(field))
            changed = True
        elif _needs_json_array(field.type):
            values = [
                _json_array_value(value, field.type)
                for value in column.to_pylist()
            ]
            arrays.append(pa.array(values, _json_array_type(field.type)))
            fields.append(_json_array_field(field))
            changed = True
        elif _needs_text_array(field.type):
            element_type = field.type.value_type
            values = [
                None
                if value is None
                else [
                    _string_value(item, element_type) for item in value
                ]
                for value in column.to_pylist()
            ]
            arrays.append(pa.array(values, pa.list_(pa.string())))
            fields.append(
                _with_array_marker(
                    field.with_type(pa.list_(pa.string())),
                    _array_marker(field),
                )
            )
            changed = True
        else:
            marker = _array_marker(field) if _is_list(field.type) else None
            new_field = _with_array_marker(field, marker)
            arrays.append(column.combine_chunks())
            fields.append(new_field)
            if (
                new_field.type != field.type
                or (new_field.metadata or {}) != (field.metadata or {})
            ):
                changed = True

    if not changed:
        return table

    return pa.table(arrays, schema=pa.schema(fields, metadata=table.schema.metadata))
