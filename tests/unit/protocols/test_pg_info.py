from mdtpdb.protocols.postgres.handlers.info import _info_call
from mdtpdb.protocols.postgres.handlers.roles import _role_command, _user_command
from mdtpdb.protocols.postgres.parsing import _is_comment_only, _kill_target


def test_info_call_names():
    assert _info_call("SELECT mdp_version()") == [("mdp_version", None)]
    assert _info_call("SELECT mdp_duckdb_version()") == [
        ("mdp_duckdb_version", None)
    ]
    assert _info_call("select mdp_session_id();") == [
        ("mdp_session_id", None)
    ]
    assert _info_call("SELECT MDP_CURRENT_USER() AS user") == [
        ("mdp_current_user", "user")
    ]
    assert _info_call("SELECT mdp_uptime_seconds(); -- 14.035") == [
        ("mdp_uptime_seconds", None)
    ]
    assert _info_call("SELECT mdp_refresh_metadata()") == [
        ("mdp_refresh_metadata", None)
    ]
    assert _info_call("SELECT mdp_version() /* note */") == [
        ("mdp_version", None)
    ]
    assert _info_call("SELECT pg_backend_pid()") == [
        ("pg_backend_pid", None)
    ]
    assert _info_call(
        "SELECT mdp_version(), mdp_current_user() AS who"
    ) == [
        ("mdp_version", None),
        ("mdp_current_user", "who"),
    ]


def test_comment_only_statement():
    assert _is_comment_only("-- 8be7128d-...")
    assert _is_comment_only("  /* tail */  ")
    assert not _is_comment_only("SELECT 1 -- tail")


def test_kill_target_forms():
    sid = "8be7128d-1234-5678-9abc-def012345678"
    assert _kill_target(f"KILL '{sid}'") == sid
    assert _kill_target(f"kill {sid};") == sid
    assert _kill_target(f"SELECT mdp_kill('{sid}')") == sid
    assert _kill_target("kill not-a-uuid") is None
    assert _kill_target("select 1") is None


def test_info_call_rejects_arguments_and_other_sql():
    assert _info_call("SELECT mdp_version('x')") is None
    assert _info_call("SELECT 1") is None
    assert _info_call("SELECT mdp_query('select 1')") is None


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


def test_user_commands():
    assert _user_command(
        "CREATE USER alice WITH PASSWORD 'Password1!'"
    ) == {
        "kind": "create",
        "name": "alice",
        "password": "Password1!",
        "superuser": False,
    }
    assert _user_command("DROP USER bob") == {
        "kind": "drop",
        "name": "bob",
        "if_exists": False,
    }
    assert _user_command('DROP USER IF EXISTS "Bob"') == {
        "kind": "drop",
        "name": "Bob",
        "if_exists": True,
    }
    assert _user_command("DROP ROLE bob") is None


def test_backup_metadata_call_forms():
    from mdtpdb.protocols.postgres.parsing import _backup_metadata_call

    assert _backup_metadata_call(
        "SELECT mdp_backup_metadata('/backups/meta.duckdb')"
    ) == "/backups/meta.duckdb"
    assert _backup_metadata_call(
        "select * from mdp_backup_metadata('C:\\\\tmp\\\\meta.duckdb');"
    ) == "C:\\\\tmp\\\\meta.duckdb"
    assert _backup_metadata_call(
        "SELECT mdp_backup_metadata('a''b.duckdb')"
    ) == "a'b.duckdb"
    assert _backup_metadata_call("select 1") is None
    assert _backup_metadata_call("select mdp_backup_metadata()") is None


def test_full_backup_call_forms():
    from mdtpdb.protocols.postgres.parsing import parse_admin_call

    call = parse_admin_call(
        "SELECT * FROM mdp_full_backup('/backups/meta.duckdb', 'demo', 60)"
    )
    assert call is not None
    assert call.name == "mdp_full_backup"
    assert call.args == {
        "path": "/backups/meta.duckdb",
        "database": "demo",
        "ttl_seconds": 60,
    }
    assert parse_admin_call(
        "SELECT mdp_full_backup('/backups/meta.duckdb', 'demo')"
    ).args["ttl_seconds"] is None


def test_import_call_accepts_select_star_from_form():
    from mdtpdb.protocols.postgres.parsing import _import_call

    assert _import_call(
        "SELECT * FROM mdp_import_duckdb('/tmp/source.duckdb', 'new_db')"
    ) == ("/tmp/source.duckdb", "new_db")
    assert _import_call(
        "SELECT mdp_import_duckdb('/tmp/source.duckdb')"
    ) == ("/tmp/source.duckdb", None)
