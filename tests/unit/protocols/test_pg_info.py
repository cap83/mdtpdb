from mdtpdb.protocols.pg_server import _info_call, _is_comment_only, _kill_target, _role_command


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
    assert _info_call("SELECT mdtpdb_refresh_metadata()") == (
        "mdtpdb_refresh_metadata",
        None,
    )
    assert _info_call("SELECT mdtpdb_version() /* note */") == (
        "mdtpdb_version",
        None,
    )


def test_comment_only_statement():
    assert _is_comment_only("-- 8be7128d-...")
    assert _is_comment_only("  /* tail */  ")
    assert not _is_comment_only("SELECT 1 -- tail")


def test_kill_target_forms():
    sid = "8be7128d-1234-5678-9abc-def012345678"
    assert _kill_target(f"KILL '{sid}'") == sid
    assert _kill_target(f"kill {sid};") == sid
    assert _kill_target(f"SELECT mdtpdb_kill('{sid}')") == sid
    assert _kill_target("kill not-a-uuid") is None
    assert _kill_target("select 1") is None


def test_info_call_rejects_arguments_and_other_sql():
    assert _info_call("SELECT mdtpdb_version('x')") is None
    assert _info_call("SELECT 1") is None
    assert _info_call("SELECT mdtpdb_query('select 1')") is None


def test_role_commands():
    assert _role_command("CREATE ROLE analysts") == {
        "kind": "create", "role": "analysts"
    }
    assert _role_command("create role \"Data Readers\";") == {
        "kind": "create", "role": "Data Readers"
    }
    assert _role_command("DROP ROLE IF EXISTS analysts") == {
        "kind": "drop", "role": "analysts", "if_exists": True
    }
    assert _role_command("GRANT analysts TO alice") == {
        "kind": "grant", "role": "analysts", "user": "alice"
    }
    assert _role_command("REVOKE analysts FROM alice") == {
        "kind": "revoke", "role": "analysts", "user": "alice"
    }
    assert _role_command("GRANT SELECT ON TABLE t TO alice") is None

def test_backup_metadata_call_forms():
    from mdtpdb.protocols.pg_server import _backup_metadata_call

    assert _backup_metadata_call(
        "SELECT mdtpdb_backup_metadata('/backups/meta.duckdb')"
    ) == "/backups/meta.duckdb"
    assert _backup_metadata_call(
        "select * from mdtpdb_backup_metadata('C:\\\\tmp\\\\meta.duckdb');"
    ) == "C:\\\\tmp\\\\meta.duckdb"
    assert _backup_metadata_call(
        "SELECT mdtpdb_backup_metadata('a''b.duckdb')"
    ) == "a'b.duckdb"
    assert _backup_metadata_call("select 1") is None
    assert _backup_metadata_call("select mdtpdb_backup_metadata()") is None


def test_import_call_accepts_select_star_from_form():
    from mdtpdb.protocols.pg_server import _import_call

    assert _import_call(
        "SELECT * FROM mdtpdb_import_duckdb('/tmp/source.duckdb', 'new_db')"
    ) == ("/tmp/source.duckdb", "new_db")
    assert _import_call(
        "SELECT mdtpdb_import_duckdb('/tmp/source.duckdb')"
    ) == ("/tmp/source.duckdb", None)
