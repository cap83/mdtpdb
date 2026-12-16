from mdtpdb.core.sqltext import lookup_name, quote_string_literal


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
