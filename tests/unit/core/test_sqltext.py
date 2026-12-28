from mdtpdb.sql.text import lookup_name, quote_identifier, quote_string_literal


def test_lookup_name_exact_and_case_insensitive():
    mapping = {"Orders": "exact", "other": "lower"}

    assert lookup_name(mapping, "Orders") == "exact"
    assert lookup_name(mapping, "orders") == "exact"
    assert lookup_name(mapping, "other") == "lower"
    assert lookup_name(mapping, "missing") is None


def test_lookup_name_empty_mapping():
    assert lookup_name({}, "x") is None


def test_quote_string_literal_escapes_quotes():
    assert quote_string_literal("it's") == "'it''s'"
    assert quote_string_literal("plain") == "'plain'"


def test_quote_identifier_escapes_double_quotes():
    assert quote_identifier('a"b') == '"a""b"'
    assert quote_identifier("plain") == '"plain"'

def test_lookup_name_with_precomputed_folded_map():
    from mdtpdb.sql.text import folded_name_map

    mapping = {"Orders": "first", "ORDERS": "second", "other": "lower"}
    folded = folded_name_map(mapping)

    assert folded["orders"] == "first"
    assert lookup_name(mapping, "Orders", folded=folded) == "first"
    assert lookup_name(mapping, "orders", folded=folded) == "first"
    assert lookup_name(mapping, "missing", folded=folded) is None
