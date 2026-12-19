from __future__ import annotations

import datetime
from pathlib import Path

import duckdb
import pyarrow as pa
import pytest

from mdtpdb.catalog.api.commands import (
    AlterObjectSchema,
    AlterPartition,
    AlterPartitionPolicy,
    CreateDatabase,
    CreateTable,
    Drop,
    PartitionTable,
    TruncateTable,
    parse_command,
)
from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.catalog.operations.service import CatalogError, CatalogService
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.rewrite import SessionContext, rewrite_sql


@pytest.fixture
def catalog(workdir):
    Metadata.reset()
    con = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(con)
    service = CatalogService(
        DuckDBMetadataRepository(con),
        lambda: None,
        default_database="main",
    )
    service.execute(
        CreateDatabase(name="main", location=str(workdir / "db"))
    )
    try:
        yield service, con
    finally:
        con.close()
        Metadata.reset()


def _create_range(service, name="events"):
    service.execute(
        parse_command(
            f"CREATE TABLE {name} "
            "(event_date DATE, id BIGINT) PARTITION BY RANGE (event_date)"
        ),
        database_hint="main",
    )
    service.execute(
        parse_command(
            f"ALTER TABLE {name} ADD PARTITION p2026_01 "
            "FOR VALUES FROM ('2026-01-01') TO ('2026-02-01')"
        ),
        database_hint="main",
    )
    service.execute(
        parse_command(
            f"ALTER TABLE {name} ADD PARTITION p2026_02 "
            "FOR VALUES FROM ('2026-02-01') TO ('2026-03-01')"
        ),
        database_hint="main",
    )


def test_partition_command_parsing():
    create = parse_command(
        "CREATE TABLE events (event_date DATE, id BIGINT) "
        "PARTITION BY RANGE (event_date)"
    )
    assert isinstance(create, CreateTable)
    assert create.partition_strategy == "range"
    assert create.partition_column == "event_date"

    add = parse_command(
        "ALTER TABLE events ADD PARTITION p2026_01 "
        "FOR VALUES FROM ('2026-01-01') TO ('2026-02-01')"
    )
    assert isinstance(add, AlterPartition)
    assert add.action == "add"
    assert add.name == "p2026_01"
    assert add.lower == "2026-01-01"
    assert add.upper == "2026-02-01"

    lst = parse_command(
        "ALTER TABLE regions ADD PARTITION p_eu FOR VALUES IN ('eu', 'uk')"
    )
    assert isinstance(lst, AlterPartition)
    assert lst.values == ["eu", "uk"]

    drop = parse_command("ALTER TABLE events DROP PARTITION p2026_01")
    assert isinstance(drop, AlterPartition)
    assert drop.action == "drop"

    convert = parse_command(
        "ALTER TABLE events PARTITION BY RANGE (pickup_datetime) "
        "INTERVAL '1 month'"
    )
    assert isinstance(convert, PartitionTable)
    assert convert.column == "pickup_datetime"
    assert convert.interval == "1 month"


def test_range_table_routes_and_prunes(catalog):
    service, con = catalog
    _create_range(service)
    data = pa.table(
        {
            "event_date": pa.array(
                [
                    datetime.date(2026, 1, 10),
                    datetime.date(2026, 2, 10),
                    datetime.date(2026, 1, 20),
                ],
                type=pa.date32(),
            ),
            "id": pa.array([1, 2, 3], type=pa.int64()),
        }
    )
    service.ingest(
        ["events"],
        data,
        database_hint="main",
        mode="append",
        operation_id="op1",
    )
    table = Metadata.get().get_table("main", "public", "events")
    assert [len(part.files) for part in table.partitions] == [1, 1]
    assert [part.rows for part in table.partitions] == [2, 1]

    all_sql = rewrite_sql(
        "SELECT * FROM events ORDER BY id",
        Metadata.get(),
        SessionContext(database="main"),
    )
    assert "p2026_01" in all_sql and "p2026_02" in all_sql

    jan_sql = rewrite_sql(
        "SELECT * FROM events WHERE event_date >= DATE '2026-01-01' "
        "AND event_date < DATE '2026-02-01' ORDER BY id",
        Metadata.get(),
        SessionContext(database="main"),
    )
    assert "p2026_01" in jan_sql
    assert "p2026_02" not in jan_sql

    rows = con.execute(jan_sql).fetchall()
    assert [row[1] for row in rows] == [1, 3]


def test_list_partition_routes_and_prunes(catalog):
    service, con = catalog
    service.execute(
        parse_command(
            "CREATE TABLE regions (region TEXT, id BIGINT) "
            "PARTITION BY LIST (region)"
        ),
        database_hint="main",
    )
    service.execute(
        parse_command(
            "ALTER TABLE regions ADD PARTITION p_eu FOR VALUES IN ('eu', 'uk')"
        ),
        database_hint="main",
    )
    data = pa.table(
        {
            "region": pa.array(["eu", "uk", "us"]),
            "id": pa.array([1, 2, 3], type=pa.int64()),
        }
    )
    with pytest.raises(CatalogError, match="no partition"):
        service.ingest(
            ["regions"],
            data,
            database_hint="main",
            mode="append",
            operation_id="op-bad",
        )

    service.execute(
        parse_command(
            "ALTER TABLE regions ADD PARTITION p_us FOR VALUES IN ('us')"
        ),
        database_hint="main",
    )
    service.ingest(
        ["regions"],
        data,
        database_hint="main",
        mode="append",
        operation_id="op2",
    )
    eu_sql = rewrite_sql(
        "SELECT * FROM regions WHERE region = 'eu'",
        Metadata.get(),
        SessionContext(database="main"),
    )
    assert "p_eu" in eu_sql
    assert "p_us" not in eu_sql
    assert con.execute(eu_sql).fetchall() == [("eu", 1)]


def test_range_overlap_and_drop(catalog):
    service, con = catalog
    _create_range(service)
    with pytest.raises(CatalogError, match="overlaps"):
        service.execute(
            parse_command(
                "ALTER TABLE events ADD PARTITION p_bad "
                "FOR VALUES FROM ('2026-01-15') TO ('2026-02-15')"
            ),
            database_hint="main",
        )
    service.execute(
        parse_command(
            "ALTER TABLE events ADD PARTITION p2026_03 "
            "FOR VALUES FROM ('2026-03-01') TO ('2026-04-01')"
        ),
        database_hint="main",
    )
    service.execute(
        parse_command("ALTER TABLE events DROP PARTITION p2026_03"),
        database_hint="main",
    )
    table = Metadata.get().get_table("main", "public", "events")
    assert {part.name for part in table.partitions} == {"p2026_01", "p2026_02"}
    empty_sql = rewrite_sql(
        "SELECT * FROM events",
        Metadata.get(),
        SessionContext(database="main"),
    )
    # No data has been ingested: the relation still exists with its schema.
    assert "WHERE FALSE" in empty_sql


def test_catalog_table_persistence_uses_named_columns():
    """Adding catalog fields must not shift values in an older catalog."""
    from mdtpdb.catalog.metadata.model import (
        ColumnMetadata,
        DatabaseMetadata,
        SchemaMetadata,
        TableMetadata,
    )

    con = duckdb.connect(":memory:")
    con.execute(
        """
        CREATE TABLE catalog_table (
            id INTEGER PRIMARY KEY,
            oid INTEGER,
            owner_oid INTEGER,
            schema_id INTEGER,
            name VARCHAR,
            location VARCHAR,
            format VARCHAR,
            compression VARCHAR,
            partition_columns VARCHAR,
            tags VARCHAR,
            files VARCHAR
        )
        """
    )
    DuckDBMetadataRepository.ensure_catalog_db(con)
    Metadata.reset()
    catalog_meta = Metadata.get()
    database = catalog_meta.add_database(
        DatabaseMetadata(name="main", location="data")
    )
    schema = database.add_schema(
        SchemaMetadata(database_id=database.id, name="public")
    )
    table = schema.add_table(
        TableMetadata(
            schema_id=schema.id,
            name="events",
            partition_strategy="range",
            partition_column="event_date",
            partition_columns=["event_date"],
        )
    )
    table.add_column(
        ColumnMetadata(
            table_id=0,
            name="event_date",
            data_type="DATE",
            ordinal=0,
        )
    )
    repo = DuckDBMetadataRepository(con)
    repo.save()
    row = con.execute(
        "SELECT partition_columns, partition_strategy, partition_column "
        "FROM catalog_table"
    ).fetchone()
    assert row == ('["event_date"]', "range", "event_date")
    con.close()
    Metadata.reset()


def _ingest_range(service):
    import pyarrow as pa

    data = pa.table(
        {
            "event_date": pa.array(
                [datetime.date(2026, 1, 10), datetime.date(2026, 2, 10)],
                type=pa.date32(),
            ),
            "id": pa.array([1, 2], type=pa.int64()),
        }
    )
    service.ingest(
        ["events"], data, database_hint="main", mode="append", operation_id="op"
    )


def test_partitioned_table_schema_move_and_truncate(catalog):
    service, con = catalog
    _create_range(service)
    service.execute(parse_command("CREATE SCHEMA archive"), database_hint="main")
    _ingest_range(service)
    table = Metadata.get().get_table("main", "public", "events")
    old_folder = Path(table.location)
    service.execute(
        AlterObjectSchema(kind="table", parts=["events"], new_schema="archive"),
        database_hint="main",
    )
    table = Metadata.get().get_table("main", "archive", "events")
    assert Path(table.location) != old_folder
    assert (Path(table.location) / "partitions" / "p2026_01").is_dir()
    sql = rewrite_sql(
        "SELECT * FROM archive.events ORDER BY id",
        Metadata.get(),
        SessionContext(database="main"),
    )
    assert con.execute(sql).fetchall() == [
        (datetime.date(2026, 1, 10), 1),
        (datetime.date(2026, 2, 10), 2),
    ]

    service.execute(
        TruncateTable(parts=["archive", "events"]), database_hint="main"
    )
    table = Metadata.get().get_table("main", "archive", "events")
    assert table.partitions
    assert all(not part.files and part.rows == 0 for part in table.partitions)
    assert con.execute(
        rewrite_sql(
            "SELECT count(*) FROM archive.events",
            Metadata.get(),
            SessionContext(database="main"),
        )
    ).fetchone() == (0,)


def test_drop_partitioned_table_removes_catalog_rows(catalog):
    service, con = catalog
    _create_range(service)
    _ingest_range(service)
    service.execute(Drop(parts=["events"], kind="table"), database_hint="main")
    assert Metadata.get().get_table("main", "public", "events") is None
    assert con.execute("SELECT count(*) FROM catalog_partition").fetchone()[0] == 0


def test_partition_truncate_keeps_files_when_catalog_commit_fails(catalog, monkeypatch):
    service, _ = catalog
    _create_range(service)
    _ingest_range(service)
    table = Metadata.get().get_table("main", "public", "events")
    folder = Path(table.location) / "partitions" / "p2026_01"
    files = list(folder.glob("*.parquet"))
    assert files

    def fail_persist():
        raise RuntimeError("catalog commit failed")

    monkeypatch.setattr(service, "_persist", fail_persist)
    with pytest.raises(RuntimeError, match="catalog commit failed"):
        service.execute(
            parse_command("ALTER TABLE events TRUNCATE PARTITION p2026_01"),
            database_hint="main",
        )

    assert all(path.exists() for path in files)


def test_partition_drop_keeps_folder_when_catalog_commit_fails(catalog, monkeypatch):
    service, _ = catalog
    _create_range(service)
    _ingest_range(service)
    table = Metadata.get().get_table("main", "public", "events")
    folder = Path(table.location) / "partitions" / "p2026_01"
    assert folder.is_dir()

    def fail_persist():
        raise RuntimeError("catalog commit failed")

    monkeypatch.setattr(service, "_persist", fail_persist)
    with pytest.raises(RuntimeError, match="catalog commit failed"):
        service.execute(
            parse_command("ALTER TABLE events DROP PARTITION p2026_01"),
            database_hint="main",
        )

    assert folder.is_dir()
    assert list(folder.glob("*.parquet"))


def test_retention_keeps_expired_folder_when_catalog_commit_fails(catalog, monkeypatch):
    service, _ = catalog
    _create_range(service)
    _ingest_range(service)
    service.execute(
        parse_command("ALTER TABLE events SET PARTITION RETENTION '1 month'"),
        database_hint="main",
    )
    table = Metadata.get().get_table("main", "public", "events")
    folder = Path(table.location) / "partitions" / "p2026_01"
    assert folder.is_dir()

    def fail_persist():
        raise RuntimeError("catalog commit failed")

    monkeypatch.setattr(service, "_persist", fail_persist)
    with pytest.raises(RuntimeError, match="catalog commit failed"):
        service.prune_expired_partitions(now=datetime.datetime(2026, 3, 15))

    assert folder.is_dir()
    assert list(folder.glob("*.parquet"))


def test_partition_existing_table_in_place(catalog):
    service, con = catalog
    import pyarrow as pa

    data = pa.table(
        {
            "pickup_datetime": pa.array(
                [
                    datetime.datetime(2026, 1, 10),
                    datetime.datetime(2026, 1, 20),
                    datetime.datetime(2026, 2, 5),
                ],
                type=pa.timestamp("us"),
            ),
            "id": pa.array([1, 2, 3], type=pa.int64()),
        }
    )
    service.ingest(
        ["events"], data, database_hint="main", mode="append", operation_id="op"
    )
    service.execute(
        parse_command(
            "ALTER TABLE events PARTITION BY RANGE (pickup_datetime) "
            "INTERVAL '1 month'"
        ),
        database_hint="main",
    )
    table = Metadata.get().get_table("main", "public", "events")
    assert table.partition_strategy == "range"
    assert table.files == []
    assert {part.name for part in table.partitions} == {"p2026_01", "p2026_02"}
    assert [part.rows for part in table.partitions] == [2, 1]
    assert con.execute(
        rewrite_sql(
            "SELECT * FROM events ORDER BY id",
            Metadata.get(),
            SessionContext(database="main"),
        )
    ).fetchall() == [
        (datetime.datetime(2026, 1, 10), 1),
        (datetime.datetime(2026, 1, 20), 2),
        (datetime.datetime(2026, 2, 5), 3),
    ]
    assert not any(
        path.is_file()
        for path in Path(table.location).glob("*.parquet")
    )

def test_partition_policy_parsing():
    interval = parse_command(
        "ALTER TABLE events SET PARTITION INTERVAL '1 month'"
    )
    retention = parse_command(
        "ALTER TABLE events SET PARTITION RETENTION '12 months'"
    )
    assert isinstance(interval, AlterPartitionPolicy)
    assert interval.interval == "1 month"
    assert interval.retention is None
    assert isinstance(retention, AlterPartitionPolicy)
    assert retention.retention == "12 months"
    assert retention.interval is None


def test_partition_policy_auto_creates_and_retains(catalog):
    service, _ = catalog
    service.execute(
        parse_command(
            "CREATE TABLE auto_events (event_date DATE, id BIGINT) "
            "PARTITION BY RANGE (event_date)"
        ),
        database_hint="main",
    )
    service.execute(
        parse_command(
            "ALTER TABLE auto_events SET PARTITION INTERVAL '1 month'"
        ),
        database_hint="main",
    )
    data = pa.table(
        {
            "event_date": pa.array(
                [
                    datetime.date(2026, 1, 10),
                    datetime.date(2026, 2, 10),
                    datetime.date(2026, 3, 10),
                ],
                type=pa.date32(),
            ),
            "id": [1, 2, 3],
        }
    )
    service.ingest(
        ["auto_events"], data, database_hint="main", operation_id="auto-1"
    )

    table = Metadata.get().get_table("main", "public", "auto_events")
    assert table.partition_interval == "1 month"
    assert [part.name for part in table.partitions] == [
        "p2026_01",
        "p2026_02",
        "p2026_03",
    ]
    assert [part.rows for part in table.partitions] == [1, 1, 1]
    assert table.partitions[0].lower == "2026-01-01"
    assert table.partitions[0].upper == "2026-02-01"

    service.execute(
        parse_command(
            "ALTER TABLE auto_events SET PARTITION RETENTION '1 month'"
        ),
        database_hint="main",
    )
    removed = service.prune_expired_partitions(
        now=datetime.datetime(2026, 3, 15)
    )["removed"]
    assert [item["partition"] for item in removed] == ["p2026_01"]

    table = Metadata.get().get_table("main", "public", "auto_events")
    assert [part.name for part in table.partitions] == [
        "p2026_02",
        "p2026_03",
    ]
    january = (
        Path(table.location) / "partitions" / "p2026_01"
    )
    assert not january.exists()

def test_partition_lease_blocks_prune_and_drop(catalog):
    service, _ = catalog
    service.execute(
        parse_command(
            "CREATE TABLE lease_events (event_date DATE, id BIGINT) "
            "PARTITION BY RANGE (event_date)"
        ),
        database_hint="main",
    )
    service.execute(
        parse_command(
            "ALTER TABLE lease_events "
            "SET PARTITION INTERVAL '1 month'"
        ),
        database_hint="main",
    )
    service.ingest(
        ["lease_events"],
        pa.table(
            {
                "event_date": pa.array(
                    [datetime.date(2026, 1, 10), datetime.date(2026, 2, 10)],
                    type=pa.date32(),
                ),
                "id": [1, 2],
            }
        ),
        database_hint="main",
    )
    service.execute(
        parse_command(
            "ALTER TABLE lease_events "
            "SET PARTITION RETENTION '1 month'"
        ),
        database_hint="main",
    )
    token = service.acquire_partition_lease(
        "main",
        "public",
        "lease_events",
        "p2026_01",
        owner="test-dml",
    )
    try:
        assert service.prune_expired_partitions(
            now=datetime.datetime(2026, 3, 15)
        )["removed"] == []
        with pytest.raises(CatalogError):
            service.execute(
                parse_command(
                    "ALTER TABLE lease_events DROP PARTITION p2026_01"
                ),
                database_hint="main",
            )
    finally:
        service.release_partition_lease(token)

    removed = service.prune_expired_partitions(
        now=datetime.datetime(2026, 3, 15)
    )["removed"]
    assert [item["partition"] for item in removed] == ["p2026_01"]
