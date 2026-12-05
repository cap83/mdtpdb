from mdtpdb.protocols.pg_server import _query_call


def test_query_call_scalar_form():
    assert _query_call("SELECT mdtpdb_query('select 1')") == "select 1"


def test_query_call_from_form():
    assert (
        _query_call("SELECT * FROM mdtpdb_query('select 1 as x');")
        == "select 1 as x"
    )


def test_query_call_decodes_escaped_quotes():
    assert (
        _query_call("SELECT mdtpdb_query('select ''it''''s'' as x')")
        == "select 'it''s' as x"
    )


def test_query_call_ignores_other_sql():
    assert _query_call("SELECT 1") is None
    assert _query_call("SELECT mdtpdb_query(123)") is None
    assert _query_call("ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO a") is None
