from pathlib import Path

import pyarrow as pa

from mdtpdb.catalog.metadata.model import (
    DatabaseMetadata,
    DefaultPrivilegeMetadata,
    GrantMetadata,
    Metadata,
    SchemaMetadata,
    TableMetadata,
    UserMetadata,
)
from mdtpdb.system_views.sessions import (
    execute_system_query,
    referenced_system_tables,
)
from mdtpdb.system_views.system import (
    default_privilege_rows,
    privilege_rows,
    storage_rows,
)
from mdtpdb.runtime.proc_stats import process_stats
from mdtpdb.runtime.server_view import server_info_row
from mdtpdb.system_views.catalog import system_view_schema
from mdtpdb.system_views.registry import SYSTEM_VIEW_NAMES, system_view_oid
from mdtpdb.system_views.replication import replication_status_table


def make_metadata(tmp_path: Path):
    Metadata.reset()
    metadata = Metadata()
    user = UserMetadata(name="admin", is_superuser=True)
    database = DatabaseMetadata(name="demo", location=str(tmp_path), owner_oid=user.oid)
    metadata.databases[database.name] = database
    schema = SchemaMetadata(database_id=database.id, name="public", owner_oid=user.oid)
    database.add_schema(schema)
    table_dir = tmp_path / "public" / "sales"
    table_dir.mkdir(parents=True)
    (table_dir / "part.parquet").write_bytes(b"x" * 1234)
    table = TableMetadata(
        schema_id=schema.id,
        name="sales",
        location=str(table_dir),
        owner_oid=user.oid,
    )
    schema.add_table(table)
    metadata.users = [user]
    metadata.roles = []
    metadata.grants = [
        GrantMetadata(
            subject_oid=user.oid,
            object_kind="table",
            object_oid=table.oid,
            privilege="SELECT",
        )
    ]
    metadata.default_privileges = [
        DefaultPrivilegeMetadata(
            owner_oid=user.oid,
            database_oid=database.id,
            object_kind="table",
            subject_oid=user.oid,
            privilege="SELECT",
        )
    ]
    return metadata, database, schema, table, user


def test_storage_rows(tmp_path):
    metadata, database, _, table, _ = make_metadata(tmp_path)

    databases, tables = storage_rows(metadata, snapshot_version=7)

    assert databases[0]["database_name"] == "demo"
    assert databases[0]["size_bytes"] == 1234
    assert databases[0]["snapshot_version"] == 7
    assert tables[0]["table_name"] == "sales"
    assert tables[0]["size_bytes"] == 1234
    assert tables[0]["file_count"] == 1


def test_query_log_view_is_empty_without_files():
    table = execute_system_query(
        "SELECT * FROM mdp.query_log",
        [],
        [],
        [],
        query_log_files=[],
    )
    assert table.num_rows == 0
    assert table.schema.names == [
        "started_at",
        "host",
        "protocol",
        "user_name",
        "database_name",
        "schema_name",
        "client_ip",
        "session_id",
        "status",
        "sqlstate",
        "duration_ms",
        "error",
        "sql",
    ]


def test_privilege_rows(tmp_path):
    metadata, database, schema, table, user = make_metadata(tmp_path)

    rows = privilege_rows(metadata)
    defaults = default_privilege_rows(metadata)

    assert rows == [
        {
            "grantee": "admin",
            "grantee_type": "user",
            "grantor": "admin",
            "privilege": "SELECT",
            "object_type": "table",
            "database_name": "demo",
            "schema_name": "public",
            "object_name": "sales",
            "object_owner": "admin",
            "grantable": False,
        }
    ]
    assert defaults[0]["owner_name"] == "admin"
    assert defaults[0]["schema_name"] == "*"


def test_new_system_view_names_are_detected():
    names = referenced_system_tables(
        "select * from mdp.database_sizes "
        "join mdp.active_queries using (database_name)"
    )

    assert names == {"database_sizes", "active_queries"}


def test_new_views_are_queryable_with_empty_rows():
    ddl = {
        "active_queries": "select * from mdp.active_queries",
        "database_sizes": "select * from mdp.database_sizes",
        "table_sizes": "select * from mdp.table_sizes",
        "system_metrics": "select * from mdp.system_metrics",
        "privileges": "select * from mdp.privileges",
        "default_privileges": "select * from mdp.default_privileges",
        "compaction_status": "select * from mdp.compaction_status",
        "compaction_tables": "select * from mdp.compaction_tables",
        "compaction_runs": "select * from mdp.compaction_runs",
        "compaction_errors": "select * from mdp.compaction_errors",
        "compaction_files": "select * from mdp.compaction_files",
        "dml_wal": "select * from mdp.dml_wal",
        "replication_status": "select * from mdp.replication_status",
    }
    for name, sql in ddl.items():
        table = execute_system_query(sql, [], [], [])
        assert table.num_columns > 0, name


def test_replication_status_view_has_admin_fields():
    table = replication_status_table(
        [
            {
                "role": "replica",
                "read_only": True,
                "cluster_id": "cluster",
                "node_id": "replica-1",
                "epoch": 2,
                "state": "idle",
                "applied_version": 10,
                "primary_version": 12,
                "lag_versions": 2,
                "primary_url": "grpc://primary:8815",
                "listen": "",
                "last_apply_at": 1700000000.0,
                "last_checked_at": 1700000001.0,
                "last_change_at": 1700000000.5,
                "last_error": None,
            }
        ]
    )
    row = table.to_pylist()[0]
    assert row["role"] == "replica"
    assert row["read_only"] is True
    assert row["applied_version"] == 10
    assert row["primary_version"] == 12
    assert row["lag_versions"] == 2
    assert row["last_apply_at"] is not None
    assert table.schema.field("last_apply_at").type == pa.timestamp("us")


def test_server_info_reports_mode_and_read_only():
    import duckdb
    class FakeServer:
        replication_state = type("State", (), {"role": "replica"})()
        read_only = True

        def health(self):
            return {"sessions": 3, "catalog_snapshot": 5}

        def is_read_only(self):
            return True

    row = server_info_row(FakeServer())
    assert row["mode"] == "replica"
    assert row["duckdb_version"] == duckdb.__version__
    assert row["api_version"] == "v1"
    assert row["api_major"] == 1
    assert row["supported_api_versions"] == ["v1"]
    assert row["read_only"] is True
    assert "catalog_replication" in row["capabilities"]


def test_process_stats_reads_this_process():
    import os

    stats = process_stats(os.getpid())
    assert stats is not None
    assert stats["cpu_seconds"] >= 0
    assert stats["memory_bytes"] is not None and stats["memory_bytes"] > 0


def test_system_views_have_catalog_identity_and_columns():
    for name in SYSTEM_VIEW_NAMES:
        assert system_view_oid(name) is not None
        schema = system_view_schema(name)
        assert schema is not None
        assert schema.names
