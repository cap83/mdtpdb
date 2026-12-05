from mdtpdb.protocols.pg_server import _info_call


def test_info_call_names():
    assert _info_call("SELECT mdtpdb_version()") == ("mdtpdb_version", None)
    assert _info_call("select mdtpdb_session_id();") == (
        "mdtpdb_session_id",
        None,
    )
    assert _info_call("SELECT MDTPDB_CURRENT_USER() AS user") == (
        "mdtpdb_current_user",
        "user",
    )
    assert _info_call("SELECT mdtpdb_uptime_seconds(); -- 14.035") == (
        "mdtpdb_uptime_seconds",
        None,
    )
    assert _info_call("SELECT mdtpdb_version() /* note */") == (
        "mdtpdb_version",
        None,
    )


def test_info_call_rejects_arguments_and_other_sql():
    assert _info_call("SELECT mdtpdb_version('x')") is None
    assert _info_call("SELECT 1") is None
    assert _info_call("SELECT mdtpdb_query('select 1')") is None
