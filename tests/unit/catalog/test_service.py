import json
import threading
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from mdtpdb.catalog.api.commands import (
    AlterDefaultPrivileges,
    AlterObjectRename,
    AlterObjectSchema,
    AlterOwner,
    CreateDatabase,
    CreateSchema,
    CreateView,
    DetachTable,
    Drop,
    Grant,
    ReassignOwned,
    RegisterTable,
    ShowDatabases,
    ShowSchemas,
    ShowTables,
    TruncateTable,
)
from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.metadata.model import (
    DEFAULT_SCHEMA,
    DefaultPrivilegeMetadata,
    GrantMetadata,
    Metadata,
    MetadataObject,
    RoleMetadata,
    RoleUserMetadata,
    UserMetadata,
)
from mdtpdb.catalog.operations.service import CatalogError, CatalogService
from mdtpdb.sql.rewrite import RewriteError


@pytest.fixture
def catalog():
    Metadata.reset()

    con = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(con)

    published = []
    service = CatalogService(
        DuckDBMetadataRepository(con),
        lambda: published.append(1),
        default_database="main",
    )

    try:
        yield service, con, published
    finally:
        con.close()


def make_parquet(workdir, name: str = "orders", query: str = "select 1 as id, 'a' as name"):
    folder = workdir / name
    folder.mkdir()

    con = duckdb.connect(":memory:")
    con.execute(
        f"copy ({query}) to ? (format parquet)",
        [str(folder / "part-0.parquet")],
    )
    con.close()

    return folder


def test_create_database(catalog, workdir):
    service, con, published = catalog
    location = workdir / "db1"

    service.execute(CreateDatabase(name="db1", location=str(location)))

    database = Metadata.get().get_database("db1")
    assert database is not None
    assert database.location == str(location)
    assert location.is_dir()
    assert DEFAULT_SCHEMA in database.schemas

    assert published
    assert con.execute("select count(*) from catalog_database").fetchone()[0] == 1


def test_create_database_duplicate(catalog, workdir):
    service, _, _ = catalog
    location = str(workdir / "db1")

    service.execute(CreateDatabase(name="db1", location=location))

    with pytest.raises(CatalogError):
        service.execute(CreateDatabase(name="db1", location=location))

    # IF NOT EXISTS does not fail
    service.execute(CreateDatabase(name="db1", location=location, if_not_exists=True))


def test_create_schema(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))

    service.execute(CreateSchema(name="marketing"))

    assert "marketing" in Metadata.get().get_database("db1").schemas


def test_register_table(catalog, workdir):
    service, con, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    folder = make_parquet(workdir)

    service.execute(RegisterTable(parts=["orders"], location=str(folder)))

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "orders")
    assert table is not None
    assert table.location == str(folder)
    assert [column.name for column in table.columns] == ["id", "name"]
    assert table.columns[0].data_type == "INTEGER"

    assert con.execute("select count(*) from catalog_table").fetchone()[0] == 1
    assert con.execute("select count(*) from catalog_column").fetchone()[0] == 2


def test_register_missing_folder(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))

    with pytest.raises(CatalogError):
        service.execute(
            RegisterTable(parts=["x"], location=str(workdir / "missing"))
        )


def test_register_duplicate_table(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    folder = make_parquet(workdir)

    service.execute(RegisterTable(parts=["orders"], location=str(folder)))

    with pytest.raises(CatalogError):
        service.execute(RegisterTable(parts=["orders"], location=str(folder)))


def test_grant_select(catalog, workdir):
    service, con, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    folder = make_parquet(workdir)
    service.execute(RegisterTable(parts=["orders"], location=str(folder)))
    UserMetadata(name="alice")

    service.execute(Grant(parts=["orders"], user="alice", privileges=["SELECT"]))

    grants = MetadataObject.catalog.get_all(GrantMetadata)
    assert len(grants) == 1
    assert grants[0].privilege == "SELECT"
    assert con.execute("select count(*) from catalog_grant").fetchone()[0] == 1

    # a repeated grant does not create a duplicate
    service.execute(Grant(parts=["orders"], user="alice", privileges=["SELECT"]))
    assert len(MetadataObject.catalog.get_all(GrantMetadata)) == 1


    service.execute(
        Grant(
            parts=["orders"],
            user="alice",
            privileges=["SELECT"],
            revoke=True,
        )
    )
    assert MetadataObject.catalog.get_all(GrantMetadata) == []
    assert con.execute("select count(*) from catalog_grant").fetchone()[0] == 0


def test_grant_and_revoke_view(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    folder = make_parquet(workdir)
    service.execute(RegisterTable(parts=["orders"], location=str(folder)))
    UserMetadata(name="admin", is_superuser=True)
    alice = UserMetadata(name="alice")

    service.execute(
        CreateView(parts=["v"], sql="select id from orders"),
        user="admin",
    )
    service.execute(
        Grant(
            parts=["v"],
            user="alice",
            privileges=["SELECT"],
            object_kind="view",
        ),
        user="admin",
    )
    grants = MetadataObject.catalog.get_all(GrantMetadata)
    assert len(grants) == 1
    assert grants[0].object_kind == "view"

    service.execute(
        Grant(
            parts=["v"],
            user="alice",
            privileges=["SELECT"],
            object_kind="view",
            revoke=True,
        ),
        user="admin",
    )
    assert MetadataObject.catalog.get_all(GrantMetadata) == []


def test_default_privileges_apply_to_new_table(catalog, workdir):
    service, con, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    bob = UserMetadata(name="bob", is_superuser=True)
    alice = UserMetadata(name="alice")

    service.execute(
        AlterDefaultPrivileges(
            owner="bob",
            privileges=["SELECT"],
            object_kind="table",
            grantees=["alice"],
        ),
        user="bob",
    )

    folder = make_parquet(workdir)
    service.execute(
        RegisterTable(parts=["orders"], location=str(folder)),
        user="bob",
    )

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "orders")
    grants = MetadataObject.catalog.get_all(GrantMetadata)

    assert any(
        grant.subject_oid == alice.oid
        and grant.object_oid == table.oid
        and grant.privilege == "SELECT"
        for grant in grants
    )
    assert con.execute(
        "select count(*) from catalog_default_privilege"
    ).fetchone()[0] == 1


def test_default_privileges_revoke_stops_future_grants(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    UserMetadata(name="bob", is_superuser=True)
    UserMetadata(name="alice")

    service.execute(
        AlterDefaultPrivileges(
            owner="bob",
            privileges=["SELECT"],
            object_kind="table",
            grantees=["alice"],
        ),
        user="bob",
    )
    service.execute(
        AlterDefaultPrivileges(
            owner="bob",
            privileges=["SELECT"],
            object_kind="table",
            grantees=["alice"],
            revoke=True,
        ),
        user="bob",
    )

    before = len(MetadataObject.catalog.get_all(GrantMetadata))
    folder = make_parquet(workdir, name="after")
    service.execute(
        RegisterTable(parts=["after"], location=str(folder)),
        user="bob",
    )

    assert len(MetadataObject.catalog.get_all(GrantMetadata)) == before
    assert MetadataObject.catalog.get_all(DefaultPrivilegeMetadata) == []


def test_default_privileges_schema_scope(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    bob = UserMetadata(name="bob", is_superuser=True)
    service.execute(CreateSchema(name="sales"), user="bob")
    alice = UserMetadata(name="alice")

    service.execute(
        AlterDefaultPrivileges(
            owner="bob",
            schemas=["sales"],
            privileges=["SELECT"],
            object_kind="table",
            grantees=["alice"],
        ),
        user="bob",
    )

    sales = make_parquet(workdir, name="sales_table")
    service.execute(
        RegisterTable(parts=["sales", "orders"], location=str(sales)),
        user="bob",
    )
    public = make_parquet(workdir, name="public_table")
    service.execute(
        RegisterTable(parts=["events"], location=str(public)),
        user="bob",
    )

    sales_table = Metadata.get().get_table("db1", "sales", "orders")
    public_table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    grants = MetadataObject.catalog.get_all(GrantMetadata)

    assert any(
        grant.subject_oid == alice.oid
        and grant.object_oid == sales_table.oid
        for grant in grants
    )
    assert not any(
        grant.subject_oid == alice.oid
        and grant.object_oid == public_table.oid
        for grant in grants
    )


def test_default_privileges_require_owner_or_superuser(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    UserMetadata(name="bob")
    UserMetadata(name="alice")

    with pytest.raises(CatalogError):
        service.execute(
            AlterDefaultPrivileges(
                owner="bob",
                privileges=["SELECT"],
                object_kind="table",
                grantees=["alice"],
            ),
            user="alice",
        )


def test_grant_unknown_user(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    folder = make_parquet(workdir)
    service.execute(RegisterTable(parts=["orders"], location=str(folder)))

    with pytest.raises(CatalogError):
        service.execute(
            Grant(parts=["orders"], user="nobody", privileges=["SELECT"])
        )


def test_grant_unsupported_privilege(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    folder = make_parquet(workdir)
    service.execute(RegisterTable(parts=["orders"], location=str(folder)))
    UserMetadata(name="alice")

    with pytest.raises(CatalogError):
        service.execute(
            Grant(parts=["orders"], user="alice", privileges=["TRUNCATE"])
        )


def test_ingest_creates_table_and_file(catalog, workdir):
    service, con, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))

    data = pa.table({"id": [1, 2], "name": ["a", "b"]})
    result = service.ingest(["events"], data)

    assert result["registered"] is True
    assert result["rows"] == 2

    folder = Path(result["location"])
    assert folder.is_dir()
    assert len(list(folder.glob("*.parquet"))) == 1

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert table is not None
    assert [column.name for column in table.columns] == ["id", "name"]
    assert table.columns[0].data_type == "BIGINT"
    assert len(table.files) == 1

    assert con.execute("select count(*) from catalog_table").fetchone()[0] == 1


def test_ingest_appends_to_existing_table(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))

    first = service.ingest(["events"], pa.table({"id": [1]}))
    second = service.ingest(["events"], pa.table({"id": [2]}))

    assert second["registered"] is False
    assert len(list(Path(second["location"]).glob("*.parquet"))) == 2
    assert first["location"] == second["location"]

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert len(table.files) == 2


def test_ingest_append_persists_manifest(catalog, workdir):
    service, con, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(["events"], pa.table({"id": [1]}))
    service.ingest(["events"], pa.table({"id": [2]}))

    row = con.execute(
        "select files from catalog_table where name = 'events'"
    ).fetchone()
    assert row is not None
    assert len(json.loads(row[0])) == 2


def test_ingest_into_missing_database(catalog):
    service, _, _ = catalog

    with pytest.raises(CatalogError):
        service.ingest(["events"], pa.table({"id": [1]}))


def test_create_view(catalog, workdir):
    service, con, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    folder = make_parquet(workdir)
    service.execute(RegisterTable(parts=["orders"], location=str(folder)))

    service.execute(CreateView(parts=["v"], sql="select id from orders"))

    schema = Metadata.get().get_database("db1").schemas[DEFAULT_SCHEMA]
    assert "v" in schema.views
    assert con.execute("select count(*) from catalog_view").fetchone()[0] == 1


def test_drop_view(catalog, workdir):
    service, con, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.execute(CreateView(parts=["v"], sql="select 1 as id"))

    service.execute(Drop(parts=["v"], kind="view"))

    schema = Metadata.get().get_database("db1").schemas[DEFAULT_SCHEMA]
    assert "v" not in schema.views
    assert con.execute("select count(*) from catalog_view").fetchone()[0] == 0


def test_drop_table_removes_managed_data(catalog, workdir):
    service, con, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(["events"], pa.table({"id": [1, 2]}))

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    folder = Path(table.location)
    assert list(folder.glob("*.parquet"))

    service.execute(Drop(parts=["events"], kind="table"))

    assert Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events") is None
    assert not folder.exists()
    assert con.execute("select count(*) from catalog_table").fetchone()[0] == 0
    assert con.execute("select count(*) from catalog_column").fetchone()[0] == 0


def test_drop_table_keeps_files_when_catalog_commit_fails(catalog, workdir, monkeypatch):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(["events"], pa.table({"id": [1, 2]}))

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    folder = Path(table.location)
    files = list(folder.glob("*.parquet"))
    assert files

    def fail_persist():
        raise RuntimeError("catalog commit failed")

    monkeypatch.setattr(service, "_persist", fail_persist)

    with pytest.raises(RuntimeError, match="catalog commit failed"):
        service.execute(Drop(parts=["events"], kind="table"))

    # The old manifest may still be on disk after a failed commit, so its
    # referenced files must remain intact.
    assert all(path.exists() for path in files)
    assert folder.exists()


def test_drop_if_exists(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))

    service.execute(Drop(parts=["missing"], kind="table", if_exists=True))
    service.execute(Drop(parts=["missing"], kind="schema", if_exists=True))
    service.execute(Drop(parts=["missing"], kind="database", if_exists=True))

    with pytest.raises(CatalogError):
        service.execute(Drop(parts=["missing"], kind="table"))


def test_drop_database_removes_catalog_data_and_access_entries(catalog, workdir):
    service, con, _ = catalog
    UserMetadata(name="admin", is_superuser=True)
    service.execute(
        CreateDatabase(name="main", location=str(workdir / "main")),
        user="admin",
    )
    service.execute(
        CreateDatabase(name="db1", location=str(workdir / "db1")),
        user="admin",
    )
    service.execute(CreateSchema(name="sales"), database_hint="db1", user="admin")
    service.ingest(
        ["sales", "events"],
        pa.table({"id": [1, 2]}),
        database_hint="db1",
        user="admin",
    )
    service.execute(
        CreateView(parts=["sales", "v"], sql="select 1 as id"),
        database_hint="db1",
        user="admin",
    )
    service.execute(
        Grant(
            parts=["db1"],
            user="admin",
            privileges=["SELECT"],
            object_kind="database",
        ),
        user="admin",
    )
    assert service.execute(
        Drop(parts=["db1"], kind="database"),
        user="admin",
    ) is None
    assert not (workdir / "db1").exists()
    assert Metadata.get().get_database("db1") is None
    assert con.execute(
        "select count(*) from catalog_database where name = 'db1'"
    ).fetchone()[0] == 0
    assert con.execute("select count(*) from catalog_table").fetchone()[0] == 0
    assert con.execute("select count(*) from catalog_view").fetchone()[0] == 0
    assert con.execute("select count(*) from catalog_grant").fetchone()[0] == 0


def test_drop_database_rejects_current_and_last_database(catalog, workdir):
    service, _, _ = catalog
    UserMetadata(name="admin", is_superuser=True)
    service.execute(
        CreateDatabase(name="main", location=str(workdir / "main")),
        user="admin",
    )
    service.execute(
        CreateDatabase(name="db1", location=str(workdir / "db1")),
        user="admin",
    )
    with pytest.raises(CatalogError, match="currently open"):
        service.execute(
            Drop(parts=["main"], kind="database"),
            database_hint="main",
            user="admin",
        )
    service.execute(Drop(parts=["db1"], kind="database"), user="admin")
    with pytest.raises(CatalogError, match="last database"):
        service.execute(Drop(parts=["main"], kind="database"), user="admin")
    assert (workdir / "main").is_dir()


def test_drop_schema_requires_cascade_and_removes_data(catalog, workdir):
    service, con, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.execute(CreateSchema(name="sales"))
    service.ingest(
        ["sales", "events"],
        pa.table({"id": [1, 2]}),
        database_hint="db1",
    )
    service.execute(
        CreateView(parts=["sales", "v"], sql="select 1 as id"),
        database_hint="db1",
    )
    folder = workdir / "db1" / "sales" / "events"
    assert folder.is_dir()

    with pytest.raises(CatalogError, match="not empty"):
        service.execute(Drop(parts=["sales"], kind="schema"))

    service.execute(Drop(parts=["sales"], kind="schema", cascade=True))
    assert not folder.exists()
    assert not (workdir / "db1" / "sales").exists()
    assert "sales" not in Metadata.get().get_database("db1").schemas
    assert con.execute("select count(*) from catalog_table").fetchone()[0] == 0
    assert con.execute("select count(*) from catalog_view").fetchone()[0] == 0


def test_drop_user_checks_ownership_and_cleans_grants(catalog, workdir):
    service, con, _ = catalog
    UserMetadata(name="admin", is_superuser=True)
    alice = UserMetadata(name="alice")
    service.execute(
        CreateDatabase(name="db1", location=str(workdir / "db1")),
        user="admin",
    )
    service.ingest(
        ["events"],
        pa.table({"id": [1]}),
        database_hint="db1",
        user="admin",
    )
    with pytest.raises(CatalogError, match="requires a superuser"):
        service.drop_user("admin", user="alice")
    service.create_role("analysts", user="admin")
    service.grant_role("analysts", "alice", user="admin")
    service.execute(
        Grant(parts=["events"], user="alice", privileges=["SELECT"]),
        database_hint="db1",
        user="admin",
    )
    service.execute(
        AlterOwner(
            kind="table",
            parts=["events"],
            owner="alice",
        ),
        database_hint="db1",
        user="admin",
    )
    with pytest.raises(CatalogError, match="owns objects"):
        service.drop_user("alice", user="admin")

    service.execute(
        ReassignOwned(old_owner="alice", new_owner="admin"),
        user="admin",
    )
    assert service.drop_user(
        "alice",
        if_exists=True,
        user="admin",
    ) == {"user": "alice", "dropped": True}
    assert all(
        grant.subject_oid != alice.oid
        for grant in MetadataObject.catalog.get_all(GrantMetadata)
    )
    assert not any(
        membership.user_id == alice.id
        for membership in MetadataObject.catalog.get_all(RoleUserMetadata)
    )
    assert con.execute(
        "select count(*) from catalog_user where name = 'alice'"
    ).fetchone()[0] == 0
    with pytest.raises(CatalogError, match="current user"):
        service.drop_user("admin", user="admin")
    assert service.drop_user(
        "missing",
        if_exists=True,
        user="admin",
    ) == {"user": "missing", "dropped": False}


def test_ingest_overwrite_replaces_manifest(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(["events"], pa.table({"id": [1, 2]}))
    first = list(Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events").files)

    service.ingest(["events"], pa.table({"id": [3]}), mode="overwrite")

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert len(table.files) == 1
    assert table.files[0] not in first


def test_parallel_ingest_keeps_all_files(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(["events"], pa.table({"id": [0]}))

    def load(index: int) -> None:
        service.ingest(["events"], pa.table({"id": [index]}))

    threads = [
        threading.Thread(target=load, args=(index,)) for index in range(1, 5)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")

    assert len(table.files) == 5
    assert len(set(table.files)) == 5

    folder = Path(table.location)
    assert len(list(folder.glob("*.parquet"))) == 5


def test_promote_creates_permanent_table(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))

    result = service.promote(
        ["persisted"],
        pa.table({"id": [1, 2, 3]}),
    )

    assert result["created"] is True
    assert result["rows"] == 3

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "persisted")
    assert table is not None
    assert table.files
    assert (Path(table.location) / table.files[0]).exists()


def test_promote_existing_requires_replace(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.promote(["persisted"], pa.table({"id": [1]}))

    with pytest.raises(CatalogError):
        service.promote(["persisted"], pa.table({"id": [2]}))

    result = service.promote(
        ["persisted"],
        pa.table({"id": [2]}),
        if_not_exists=True,
    )

    assert result["created"] is False

    replaced = service.promote(
        ["persisted"],
        pa.table({"id": [3, 4]}),
        replace=True,
    )

    assert replaced["created"] is False
    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "persisted")
    assert len(table.files) == 1
    assert replaced["rows"] == 2


def test_ingest_permissions(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(["events"], pa.table({"id": [1]}))

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    alice = UserMetadata(name="alice")
    GrantMetadata(
        subject_oid=alice.oid,
        object_kind="table",
        object_oid=table.oid,
        privilege="SELECT",
    )

    # a new table requires CREATE
    with pytest.raises(CatalogError):
        service.ingest(["other"], pa.table({"id": [1]}), user="alice")

    # append requires INSERT
    with pytest.raises(CatalogError):
        service.ingest(["events"], pa.table({"id": [2]}), user="alice")

    GrantMetadata(
        subject_oid=alice.oid,
        object_kind="table",
        object_oid=table.oid,
        privilege="INSERT",
    )

    result = service.ingest(["events"], pa.table({"id": [2]}), user="alice")
    assert result["registered"] is False


def test_show_commands(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    folder = make_parquet(workdir)
    service.execute(RegisterTable(parts=["orders"], location=str(folder)))

    assert service.execute(ShowDatabases()).to_pylist() == [{"database_name": "db1"}]
    assert service.execute(ShowSchemas()).to_pylist() == [
        {"schema_name": "mdp"},
        {"schema_name": "public"},
    ]
    assert service.execute(ShowTables()).to_pylist() == [{"table_name": "orders"}]


def test_catalog_admin_commands_require_superuser(catalog, workdir):
    service, _, _ = catalog
    alice = UserMetadata(name="alice")

    with pytest.raises(CatalogError, match="CREATE DATABASE requires a superuser"):
        service.execute(
            CreateDatabase(name="db2", location=str(workdir / "db2")),
            user="alice",
        )

    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    with pytest.raises(CatalogError, match="permission denied"):
        service.execute(CreateSchema(name="sales"), user="alice")
    with pytest.raises(CatalogError, match="GRANT/REVOKE requires a superuser"):
        service.execute(
            Grant(parts=["orders"], user="alice", privileges=["SELECT"]),
            user="alice",
        )


def test_import_duckdb_file(catalog, workdir):
    service, _, _ = catalog
    service.execute(
        CreateDatabase(name="main", location=str(workdir / "main"))
    )
    UserMetadata(name="admin", is_superuser=True)

    source = workdir / "source.duckdb"
    source_con = duckdb.connect(str(source))
    source_con.execute("create schema sales")
    source_con.execute("create table sales.orders (id integer, amount double)")
    source_con.execute("insert into sales.orders values (1, 10.0), (2, 20.0)")
    source_con.execute("create table events (id integer)")
    source_con.execute("insert into events values (7)")
    source_con.execute("create view sales.big_orders as select * from sales.orders")
    source_con.close()

    base_version = service.repository.current_version()
    result = service.import_duckdb(
        str(source), "imported", user="admin"
    )

    assert result["database"] == "imported"
    assert result["tables"] == 2
    assert result["rows"] == 3
    assert result["views_skipped"] == 1
    assert Metadata.get().get_table("imported", "sales", "orders") is not None
    assert Metadata.get().get_table("imported", "public", "events") is not None
    assert Metadata.get().get_database("imported") is not None
    # The database, its schemas and all tables are published in one version.
    assert service.repository.current_version() == base_version + 1
    assert len(service.repository.change_log_after(base_version)) == 1


def _make_import_source(workdir):
    source = workdir / "import-source.duckdb"
    source_con = duckdb.connect(str(source))
    source_con.execute("create schema sales")
    source_con.execute("create table sales.orders (id integer)")
    source_con.execute("create table events (id integer)")
    source_con.execute("insert into sales.orders values (1)")
    source_con.execute("insert into events values (2)")
    source_con.close()
    return source


def test_import_duckdb_registration_failure_rolls_back_all_metadata(
    catalog,
    workdir,
    monkeypatch,
):
    service, _, _ = catalog
    service.execute(
        CreateDatabase(name="main", location=str(workdir / "main"))
    )
    UserMetadata(name="admin", is_superuser=True)
    source = _make_import_source(workdir)
    base_version = service.repository.current_version()

    original = service._register_table
    calls = 0

    def fail_second_register(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise CatalogError("simulated import registration failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "_register_table", fail_second_register)
    with pytest.raises(CatalogError, match="simulated import registration failure"):
        service.import_duckdb(str(source), "imported", user="admin")

    assert calls == 2
    assert Metadata.get().get_database("imported") is None
    assert service.repository.current_version() == base_version
    assert not (workdir / "imported").exists()


def test_import_duckdb_keeps_files_when_publish_fails_after_commit(
    catalog,
    workdir,
    monkeypatch,
):
    service, _, _ = catalog
    service.execute(
        CreateDatabase(name="main", location=str(workdir / "main"))
    )
    UserMetadata(name="admin", is_superuser=True)
    source = _make_import_source(workdir)
    base_version = service.repository.current_version()

    def fail_publish():
        raise RuntimeError("metadata publication failed")

    monkeypatch.setattr(service, "publish", fail_publish)
    with pytest.raises(RuntimeError, match="metadata publication failed"):
        service.import_duckdb(str(source), "imported", user="admin")

    # The catalog commit already happened: do not delete the exported files
    # while cleaning up the failed response path.
    assert Metadata.get().get_database("imported") is not None
    assert service.repository.current_version() == base_version + 1
    assert (workdir / "imported").exists()


def test_role_lifecycle_and_role_grants(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    folder = make_parquet(workdir)
    service.execute(RegisterTable(parts=["orders"], location=str(folder)))
    admin = UserMetadata(name="admin", is_superuser=True)
    alice = UserMetadata(name="alice")

    service.create_role("analysts", user="admin")
    service.grant_role("analysts", "alice", user="admin")
    assert any(
        m.user_id == alice.id
        for m in MetadataObject.catalog.get_all(RoleUserMetadata)
    )

    service.execute(
        Grant(parts=["orders"], user="analysts", privileges=["SELECT"]),
        user="admin",
    )
    role = next(
        r for r in MetadataObject.catalog.get_all(RoleMetadata)
        if r.name == "analysts"
    )
    assert any(
        g.subject_oid == role.oid and g.privilege == "SELECT"
        for g in MetadataObject.catalog.get_all(GrantMetadata)
    )

    service.revoke_role("analysts", "alice", user="admin")
    assert not MetadataObject.catalog.get_all(RoleUserMetadata)
    service.drop_role("analysts", user="admin")
    assert not MetadataObject.catalog.get_all(RoleMetadata)
    assert not MetadataObject.catalog.get_all(GrantMetadata)


def test_backup_metadata_is_standalone_catalog(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    folder = make_parquet(workdir)
    service.execute(RegisterTable(parts=["orders"], location=str(folder)))
    UserMetadata(name="admin", is_superuser=True)
    service.execute(
        Grant(parts=["orders"], user="admin", privileges=["SELECT"]),
        user="admin",
    )

    target = workdir / "metadata-backup.duckdb"
    result = service.backup_metadata(target)

    assert result["path"] == str(target.resolve())
    assert result["size_bytes"] > 0
    assert result["snapshot_version"] >= 0
    assert target.is_file()

    backup = duckdb.connect(str(target), read_only=True)
    try:
        assert backup.execute(
            "select name, is_superuser from catalog_user"
        ).fetchall() == [("admin", True)]
        assert backup.execute(
            "select count(*) from catalog_table"
        ).fetchone()[0] == 1
        assert backup.execute(
            "select count(*) from catalog_grant"
        ).fetchone()[0] == 1
        assert backup.execute(
            "select name from catalog_database"
        ).fetchall() == [("db1",)]
    finally:
        backup.close()

    with pytest.raises(CatalogError, match="already exists"):
        service.backup_metadata(target)


def test_backup_metadata_can_filter_one_database(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.execute(CreateDatabase(name="db2", location=str(workdir / "db2")))
    first = make_parquet(workdir, name="first")
    second = make_parquet(workdir, name="second")
    service.execute(
        RegisterTable(parts=["orders"], location=str(first)),
        database_hint="db1",
    )
    service.execute(
        RegisterTable(parts=["orders"], location=str(second)),
        database_hint="db2",
    )

    target = workdir / "db1-metadata.duckdb"
    result = service.backup_metadata(target, database="db1")

    assert result["snapshot_version"] >= 0
    backup = duckdb.connect(str(target), read_only=True)
    try:
        assert backup.execute(
            "SELECT name FROM catalog_database"
        ).fetchall() == [("db1",)]
        assert backup.execute(
            "SELECT count(*) FROM catalog_table"
        ).fetchone()[0] == 1
        assert backup.execute(
            "SELECT count(*) FROM catalog_column"
        ).fetchone()[0] == 2
    finally:
        backup.close()

    with pytest.raises(CatalogError, match="does not exist"):
        service.backup_metadata(
            workdir / "missing-metadata.duckdb",
            database="missing",
        )
    assert not (workdir / "missing-metadata.duckdb").exists()


def test_backup_metadata_rejects_catalog_path(catalog, workdir):
    service, _, _ = catalog
    target = workdir / "source.duckdb"

    with pytest.raises(CatalogError, match="differ"):
        service.backup_metadata(target, metadata_db=str(target))

def test_create_database_does_not_reload_catalog(catalog, workdir):
    service, con, published = catalog

    def fail_load():
        raise AssertionError("repository.load() must not run during DDL")

    service.repository.load = fail_load
    service.execute(CreateDatabase(name="no_reload", location=str(workdir / "no_reload")))
    assert workdir.joinpath("no_reload").is_dir()
    assert published
    assert con.execute("select count(*) from catalog_database").fetchone()[0] == 1

def test_drop_table_does_not_reload_catalog(catalog, workdir):
    service, con, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(["events"], pa.table({"id": [1, 2]}))

    def fail_load():
        raise AssertionError("repository.load() must not run during DROP")

    service.repository.load = fail_load
    service.execute(Drop(parts=["events"], kind="table"))

    assert Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events") is None
    assert con.execute("select count(*) from catalog_table").fetchone()[0] == 0
    assert con.execute("select count(*) from catalog_column").fetchone()[0] == 0

def test_register_table_saves_only_changed_entities(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    folder = make_parquet(workdir)

    original_save_object = service.repository.save_object
    saved = []

    def counted(obj):
        saved.append(type(obj).__name__)
        return original_save_object(obj)

    service.repository.save_object = counted
    service.repository.load = lambda: (_ for _ in ()).throw(
        AssertionError("repository.load() must not run during DDL")
    )

    service.execute(RegisterTable(parts=["orders"], location=str(folder)))

    assert saved
    assert set(saved) <= {"TableMetadata", "ColumnMetadata"}
    assert "DatabaseMetadata" not in saved
    assert "SchemaMetadata" not in saved


def test_truncate_replaces_files_without_scan(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(
        ["events"],
        pa.table({"id": [1, 2, 3], "name": ["a", "b", "c"]}),
    )
    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    folder = Path(table.location)
    old_files = list(table.files)

    service.execute(TruncateTable(parts=["events"]))

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert len(table.files) == 1
    assert table.files[0].startswith("truncate-")
    assert [column.name for column in table.columns] == ["id", "name"]

    con = duckdb.connect(":memory:")
    try:
        assert con.execute(
            "select count(*) from read_parquet(?)",
            [str(folder / table.files[0])],
        ).fetchone()[0] == 0
    finally:
        con.close()

    # The old files are not removed by TRUNCATE; compaction owns that.
    for name in old_files:
        assert (folder / name).exists()


def test_detach_moves_folder_and_removes_metadata(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(
        ["events"],
        pa.table({"id": [1, 2, 3]}),
    )
    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    source = Path(table.location)
    target = workdir / "archive" / "events"

    assert source.is_dir()
    service.execute(
        DetachTable(parts=["events"], target=str(target))
    )

    assert Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events") is None
    assert not source.exists()
    assert target.is_dir()
    assert list(target.glob("*.parquet"))


def test_ctas_replace_refreshes_columns(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(["events"], pa.table({"old": [1]}))

    state = service.begin_promotion(["events"], replace=True)
    pq.write_table(pa.table({"id": [1]}), state["file_path"])
    state["columns"] = [
        {"name": "id", "data_type": "BIGINT", "nullable": True}
    ]

    service.finish_promotion(state)

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert table is not None
    assert [column.name for column in table.columns] == ["id"]


def test_successful_moves_clear_catalog_move_journal(catalog, workdir):
    service, con, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.execute(CreateSchema(name="s2"))
    service.ingest(["events"], pa.table({"id": [1, 2]}))
    service.ingest(["detach_me"], pa.table({"id": [3]}))

    service.execute(
        AlterObjectSchema(
            kind="table",
            parts=["events"],
            new_schema="s2",
        )
    )
    service.execute(
        DetachTable(
            parts=["detach_me"],
            target=str(workdir / "archive" / "detach_me"),
        )
    )

    assert con.execute("select count(*) from catalog_move").fetchone()[0] == 0


def test_failed_schema_move_rolls_back_file_and_clears_intent(catalog, workdir, monkeypatch):
    service, con, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.execute(CreateSchema(name="s1"))
    service.execute(CreateSchema(name="s2"))
    service.ingest(["s1", "events"], pa.table({"id": [1, 2]}))
    table = Metadata.get().get_table("db1", "s1", "events")
    source = Path(table.location)
    target = workdir / "db1" / "s2" / "events"

    def fail_commit(finish_move_id):
        raise RuntimeError("catalog commit failed")

    monkeypatch.setattr(service, "_commit_move_changes", fail_commit)
    with pytest.raises(CatalogError, match="cannot move table"):
        service.execute(
            AlterObjectSchema(
                kind="table",
                parts=["s1", "events"],
                new_schema="s2",
            )
        )

    assert source.is_dir()
    assert not target.exists()
    assert con.execute("select count(*) from catalog_move").fetchone()[0] == 0


def test_alter_table_set_schema_moves_managed_folder(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.execute(CreateSchema(name="s1"))
    service.execute(CreateSchema(name="s2"))
    service.ingest(["s1", "events"], pa.table({"id": [1, 2]}))

    table = Metadata.get().get_table("db1", "s1", "events")
    source = Path(table.location)
    target = workdir / "db1" / "s2" / "events"

    service.execute(
        AlterObjectSchema(
            kind="table",
            parts=["s1", "events"],
            new_schema="s2",
        )
    )

    assert Metadata.get().get_table("db1", "s1", "events") is None
    moved = Metadata.get().get_table("db1", "s2", "events")
    assert moved is not None
    assert Path(moved.location) == target
    assert not source.exists()
    assert target.is_dir()
    assert (target / moved.files[0]).is_file()


def test_alter_table_rename_moves_managed_folder(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(["events"], pa.table({"id": [1, 2]}))

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    source = Path(table.location)
    target = workdir / "db1" / DEFAULT_SCHEMA / "events_renamed"

    service.execute(
        AlterObjectRename(
            kind="table",
            parts=["events"],
            new_name="events_renamed",
        )
    )

    assert Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events") is None
    moved = Metadata.get().get_table(
        "db1", DEFAULT_SCHEMA, "events_renamed"
    )
    assert moved is not None
    assert Path(moved.location) == target
    assert not source.exists()
    assert target.is_dir()
    assert (target / moved.files[0]).is_file()


def test_alter_table_rename_can_rename_a_view(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.execute(CreateView(parts=["v"], sql="select 1 as id"))

    # dbt-postgres uses ALTER TABLE for views as well.
    service.execute(
        AlterObjectRename(
            kind="table",
            parts=["v"],
            new_name="v_renamed",
        )
    )

    views = Metadata.get().get_schema("db1", DEFAULT_SCHEMA).views
    assert "v" not in views
    assert "v_renamed" in views


def test_alter_table_rename_rejects_existing_target(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(["first"], pa.table({"id": [1]}))
    service.ingest(["second"], pa.table({"id": [2]}))

    with pytest.raises(CatalogError, match="already exists"):
        service.execute(
            AlterObjectRename(
                kind="table",
                parts=["first"],
                new_name="second",
            )
        )


def test_alter_view_set_schema_preserves_old_schema_references(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.execute(CreateSchema(name="archive"))
    service.ingest(["base"], pa.table({"id": [1]}))
    service.execute(CreateView(parts=["v"], sql="select id from base"))

    service.execute(
        AlterObjectSchema(
            kind="view",
            parts=["v"],
            new_schema="archive",
        )
    )

    assert "v" not in Metadata.get().get_schema("db1", DEFAULT_SCHEMA).views
    moved = Metadata.get().get_schema("db1", "archive").views["v"]
    # The unqualified reference meant public.base; after the move it must
    # still mean public.base rather than archive.base.
    assert "public" in moved.sql.lower()
    assert "base" in moved.sql.lower()


def test_alter_table_set_schema_rewrites_dependent_views(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.execute(CreateSchema(name="archive"))
    service.ingest(["base"], pa.table({"id": [1]}))
    service.execute(CreateView(parts=["v"], sql="select id from base"))

    service.execute(
        AlterObjectSchema(
            kind="table",
            parts=["base"],
            new_schema="archive",
        )
    )

    view = Metadata.get().get_schema("db1", DEFAULT_SCHEMA).views["v"]
    assert "archive" in view.sql.lower()
    assert Metadata.get().get_table("db1", "archive", "base") is not None


def test_alter_object_set_schema_requires_owner_and_create(catalog, workdir):
    service, _, _ = catalog
    admin = UserMetadata(name="admin", is_superuser=True)
    alice = UserMetadata(name="alice")

    service.execute(
        CreateDatabase(name="db1", location=str(workdir / "db1")),
        user="admin",
    )
    service.execute(CreateSchema(name="s1"), user="admin")
    service.execute(CreateSchema(name="s2"), user="admin")
    service.ingest(["s1", "events"], pa.table({"id": [1]}), user="admin")

    table = Metadata.get().get_table("db1", "s1", "events")
    table.owner_oid = alice.oid

    # The owner needs CREATE on the target schema.
    with pytest.raises(CatalogError, match="permission denied"):
        service.execute(
            AlterObjectSchema(
                kind="table",
                parts=["s1", "events"],
                new_schema="s2",
            ),
            user="alice",
        )

    service.execute(
        Grant(
            parts=["s2"],
            user="alice",
            privileges=["CREATE"],
            object_kind="schema",
        ),
        user="admin",
    )
    service.execute(
        AlterObjectSchema(
            kind="table",
            parts=["s1", "events"],
            new_schema="s2",
        ),
        user="alice",
    )
    assert Metadata.get().get_table("db1", "s2", "events") is not None


def test_alter_object_set_schema_rejects_non_owner(catalog, workdir):
    service, _, _ = catalog
    admin = UserMetadata(name="admin", is_superuser=True)
    alice = UserMetadata(name="alice")

    service.execute(
        CreateDatabase(name="db1", location=str(workdir / "db1")),
        user="admin",
    )
    service.execute(CreateSchema(name="s1"), user="admin")
    service.execute(CreateSchema(name="s2"), user="admin")
    service.ingest(["s1", "events"], pa.table({"id": [1]}), user="admin")
    service.execute(
        Grant(
            parts=["s2"],
            user="alice",
            privileges=["CREATE"],
            object_kind="schema",
        ),
        user="admin",
    )

    with pytest.raises(CatalogError, match="only the object owner"):
        service.execute(
            AlterObjectSchema(
                kind="table",
                parts=["s1", "events"],
                new_schema="s2",
            ),
            user="alice",
        )


def test_detach_rejects_targets_inside_a_database(catalog, workdir):
    service, _, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.ingest(["events"], pa.table({"id": [1]}))

    with pytest.raises(CatalogError, match="inside a database folder"):
        service.execute(
            DetachTable(
                parts=["events"],
                target=str(workdir / "db1" / "archive" / "events"),
            )
        )


def test_read_only_catalog_rejects_writes(catalog, workdir):
    service, _, _ = catalog
    service.set_read_only(True)
    assert service.is_read_only()

    with pytest.raises(RewriteError) as exc:
        service.execute(
            CreateDatabase(name="blocked", location=str(workdir / "blocked"))
        )
    assert exc.value.code == "25006"

    service.set_read_only(False)
    service.execute(
        CreateDatabase(name="allowed", location=str(workdir / "allowed"))
    )
    assert service.is_read_only() is False
