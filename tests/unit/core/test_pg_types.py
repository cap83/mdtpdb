import pyarrow as pa

from mdtpdb.core.pg_types import normalize_for_pg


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

    assert result.schema.field("st").type == pa.string()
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


def test_list_of_structs_becomes_json():
    table = pa.table(
        {
            "items": pa.array(
                [[{"a": 1}, {"a": 2}]],
                type=pa.list_(pa.struct([("a", pa.int32())])),
            )
        }
    )

    result = normalize_for_pg(table)

    assert result["items"][0].as_py() == '[{"a": 1}, {"a": 2}]'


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

    assert result["st"][0].as_py() is None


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
