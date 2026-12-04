"""
PG wire compatibility for nested Arrow types.

riffq maps Arrow lists to text (PG array literal) but does not support
STRUCT/MAP and returns NULL for them. Convert nested values to JSON text so
clients receive the data instead of losing it. Flight is unaffected and still
returns native Arrow values.
"""

import json

import pyarrow as pa


def _is_list(data_type) -> bool:
    return (
        pa.types.is_list(data_type)
        or pa.types.is_large_list(data_type)
        or pa.types.is_fixed_size_list(data_type)
    )


def _needs_json(data_type) -> bool:
    if pa.types.is_struct(data_type) or pa.types.is_map(data_type):
        return True

    if _is_list(data_type):
        return _needs_json(data_type.value_type)

    return False


def _needs_text_array(data_type) -> bool:
    """Primitive lists become text[]: riffq only maps string lists to arrays."""
    if not _is_list(data_type):
        return False

    if _needs_json(data_type):
        return False

    return not (
        pa.types.is_string(data_type.value_type)
        or pa.types.is_large_string(data_type.value_type)
    )


def _string_value(value, data_type):
    if value is None:
        return None
    if pa.types.is_boolean(data_type):
        return "true" if value else "false"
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


def normalize_for_pg(table: pa.Table) -> pa.Table:
    """Replace nested columns with JSON strings that riffq can serialize."""
    arrays = []
    names = []
    changed = False

    for field, column in zip(table.schema, table.columns):
        if _needs_json(field.type):
            values = [
                _json_value(value, field.type) for value in column.to_pylist()
            ]
            arrays.append(pa.array(values, pa.string()))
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
            changed = True
        else:
            arrays.append(column.combine_chunks())

        names.append(field.name)

    if not changed:
        return table

    return pa.table(arrays, names=names)
