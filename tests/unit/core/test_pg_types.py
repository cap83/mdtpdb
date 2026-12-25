import pyarrow as pa

from mdtpdb.protocols.postgres.pg_types import (
    materialize_dictionaries,
    normalize_batch_for_pg,
    normalize_for_pg,
    normalize_schema_for_pg,
)


def test_struct_becomes_json():
    table = pa.table(
        {
            "st": pa.array(
                [{"a": 1, "b": "x"}],
                type=pa.struct(
                    [("a", pa.int32()), ("b", pa.string())]
                ),
            )
        }
    )

    result = normalize_for_pg(table)

    field = result.schema.field("st")
    assert field.type == pa.string()
    assert field.metadata[b"ARROW:extension:name"] == b"arrow.json"
    assert result["st"][0].as_py() == '{"a": 1, "b": "x"}'


def test_map_becomes_json_object():
    table = pa.table(
        {
            "mp": pa.array(
                [[("a", 1), ("b", 2)]],
                type=pa.map_(pa.string(), pa.int32()),
            )
        }
    )

    result = normalize_for_pg(table)

    field = result.schema.field("mp")
    assert field.metadata[b"ARROW:extension:name"] == b"arrow.json"
    assert result["mp"][0].as_py() == '{"a": 1, "b": 2}'


def test_nested_map_inside_struct():
    table = pa.table(
        {
            "st": pa.array(
                [{"items": [("k", 3)]}],
                type=pa.struct(
                    [("items", pa.map_(pa.string(), pa.int32()))]
                ),
            )
        }
    )

    result = normalize_for_pg(table)

    assert result["st"][0].as_py() == '{"items": {"k": 3}}'


def test_list_of_structs_becomes_json_array():
    table = pa.table(
        {
            "items": pa.array(
                [[{"a": 1}, {"a": 2}]],
                type=pa.list_(pa.struct([("a", pa.int32())])),
            )
        }
    )

    result = normalize_for_pg(table)

    field = result.schema.field("items")
    assert field.type == pa.list_(pa.string())
    assert field.metadata[b"mdtpdb.pg_array"] == b"json"
    assert result["items"][0].as_py() == ['{"a": 1}', '{"a": 2}']


def test_null_nested_value_stays_null():
    table = pa.table(
        {
            "st": pa.array(
                [None],
                type=pa.struct([("a", pa.int32())]),
            )
        }
    )

    result = normalize_for_pg(table)

    field = result.schema.field("st")
    assert field.metadata[b"ARROW:extension:name"] == b"arrow.json"
    assert result["st"][0].as_py() is None


def test_list_of_maps_becomes_json_array():
    table = pa.table(
        {
            "items": pa.array(
                [[[("a", 1)], None, []], [[]]],
                type=pa.list_(
                    pa.map_(pa.string(), pa.int32())
                ),
            )
        }
    )

    result = normalize_for_pg(table)

    field = result.schema.field("items")
    assert field.type == pa.list_(pa.string())
    assert field.metadata[b"mdtpdb.pg_array"] == b"json"
    assert result["items"].to_pylist() == [
        ['{"a": 1}', None, "{}"],
        ["{}"],
    ]


def test_string_list_is_kept_as_is():
    table = pa.table({"tags": pa.array([["a", "b"]], pa.list_(pa.string()))})

    result = normalize_for_pg(table)

    assert result.schema.field("tags").type == pa.list_(pa.string())
    assert result["tags"][0].as_py() == ["a", "b"]


def test_integer_list_becomes_text_array():
    table = pa.table({"nums": pa.array([[1, 2]], pa.list_(pa.int64()))})

    result = normalize_for_pg(table)

    assert result.schema.field("nums").type == pa.list_(pa.string())
    assert result["nums"][0].as_py() == ["1", "2"]


def test_nested_integer_list_keeps_shape_and_array_marker():
    table = pa.table(
        {
            "matrix": pa.array(
                [[[1, 2], [3]]],
                type=pa.list_(pa.list_(pa.int32())),
            )
        }
    )

    result = normalize_for_pg(table)

    field = result.schema.field("matrix")
    assert field.type == pa.list_(pa.list_(pa.int32()))
    assert field.metadata[b"mdtpdb.pg_array"] == b"int4"
    assert result["matrix"][0].as_py() == [[1, 2], [3]]


def test_dictionary_enum_becomes_string():
    table = pa.table(
        {
            "mood": pa.array(
                ["happy", "sad", None],
                type=pa.dictionary(pa.int8(), pa.string()),
            )
        }
    )

    result = normalize_for_pg(table)

    assert result.schema.field("mood").type == pa.string()
    assert result["mood"].to_pylist() == ["happy", "sad", None]


def test_materialize_dictionary_batch():
    batch = pa.record_batch(
        {
            "mood": pa.array(
                ["happy", "sad", None],
                type=pa.dictionary(pa.int8(), pa.string()),
            ),
            "id": pa.array([1, 2, 3], type=pa.int32()),
        }
    )

    result = materialize_dictionaries(batch)

    assert result.schema.field("mood").type == pa.string()
    assert result.schema.field("id").type == pa.int32()
    assert result.column("mood").to_pylist() == ["happy", "sad", None]


def test_json_extension_metadata_survives_normalization():
    field = pa.field(
        "doc",
        pa.string(),
        metadata={b"ARROW:extension:name": b"arrow.json"},
    )
    table = pa.Table.from_arrays(
        [pa.array(['{"a": 1}'])],
        schema=pa.schema([field]),
    )

    result = normalize_for_pg(table)

    assert result.schema.field("doc").metadata == field.metadata


def test_normalize_batch_for_pg_matches_schema():
    batch = pa.record_batch(
        {
            "st": pa.array(
                [{"a": 1}], type=pa.struct([("a", pa.int32())])
            ),
            "nums": pa.array([[1, 2]], pa.list_(pa.int64())),
            "id": pa.array([7], pa.int64()),
        }
    )

    schema = normalize_schema_for_pg(batch.schema)
    result = normalize_batch_for_pg(batch)

    assert result.schema == schema
    assert result.schema.field("st").type == pa.string()
    assert result.schema.field("nums").type == pa.list_(pa.string())
    assert result.column("st").to_pylist() == ['{"a": 1}']
    assert result.column("nums").to_pylist() == [["1", "2"]]
