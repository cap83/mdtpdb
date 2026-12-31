import os
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pyarrow as pa
import pytest

from mdtpdb.catalog.api.commands import CreateDatabase, parse_command
from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.metadata.model import DEFAULT_SCHEMA, Metadata
from mdtpdb.catalog.operations.service import CatalogService
from mdtpdb.system_views.compaction import file_rows, table_rows
from mdtpdb.runtime.config import CompactionConfig
from mdtpdb.storage.compaction.worker import CompactionWorker


@pytest.fixture
def catalog():
    Metadata.reset()

    con = duckdb.connect(":memory:")
    DuckDBMetadataRepository.ensure_catalog_db(con)

    service = CatalogService(
        DuckDBMetadataRepository(con),
        lambda: None,
        default_database="main",
    )

    try:
        yield service, con
    finally:
        con.close()


def small_config(**overrides) -> CompactionConfig:
    values = dict(
        enabled=True,
        interval_seconds=3600,
        min_file_size_mb=128,
        min_files=4,
        target_file_size_mb=256,
        grace_seconds=0,
    )
    values.update(overrides)
    return CompactionConfig(**values)


def load_blocks(service, workdir, blocks: int, rows: int = 2):
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))

    for block in range(blocks):
        service.ingest(
            ["events"],
            pa.table({"id": list(range(block * rows, (block + 1) * rows))}),
        )


def count_rows(folder: Path) -> int:
    con = duckdb.connect(":memory:")
    try:
        return con.execute(
            "select count(*) from read_parquet(?)",
            [str(folder / "*.parquet")],
        ).fetchone()[0]
    finally:
        con.close()


def test_gc_skips_while_readers_are_active(workdir):
    folder = workdir / "table"
    folder.mkdir()
    (folder / "keep.parquet").write_bytes(b"keep")
    orphan = folder / "orphan.parquet"
    orphan.write_bytes(b"orphan")
    # Make the orphan unambiguously older than grace_seconds=0; NTFS mtime
    # rounding can otherwise put a just-written file just ahead of time.time().
    past = time.time() - 10
    os.utime(orphan, (past, past))
    catalog = SimpleNamespace(can_delete_data=lambda: False)
    worker = CompactionWorker(catalog, lambda: None, small_config())

    assert worker._gc(folder, {"keep.parquet"}) == 0
    assert orphan.exists()

    catalog.can_delete_data = lambda: True
    assert worker._gc(folder, {"keep.parquet"}) == 1
    assert not orphan.exists()


def test_compaction_merges_small_files(catalog, workdir):
    service, _ = catalog
    load_blocks(service, workdir, blocks=5)

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert len(table.files) == 5
    folder = Path(table.location)
    assert count_rows(folder) == 10

    worker = CompactionWorker(service, Metadata.get, small_config())
    stats = worker.run_once()

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert stats["tables_compacted"] == 1
    assert len(table.files) == 1
    assert table.files[0].startswith("merged-")

    # old files are deleted and no data is lost
    assert len(list(Path(table.location).glob("*.parquet"))) == 1
    assert count_rows(Path(table.location)) == 10
    run = worker.runs_snapshot()[0]
    assert {"scan_ms", "merge_ms", "commit_ms"} <= set(run)
    assert run["merge_ms"] >= 0
    assert run["commit_ms"] >= 0


def test_manual_compact_ignores_min_files(catalog, workdir):
    service, _ = catalog
    load_blocks(service, workdir, blocks=2)

    worker = CompactionWorker(service, Metadata.get, small_config())
    result = worker.compact(table="events")

    assert result["compacted"] == 1

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert len(table.files) == 1
    assert table.files[0].startswith("merged-")


def test_compaction_persists_manifest(catalog, workdir):
    service, con = catalog
    load_blocks(service, workdir, blocks=5)

    worker = CompactionWorker(service, Metadata.get, small_config())
    worker.run_once()

    row = con.execute(
        "select files from catalog_table where name = 'events'"
    ).fetchone()
    assert row is not None
    assert row[0].count("merged-") == 1

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert len(table.files) == 1
    assert table.files[0].startswith("merged-")


def test_manual_compact_unknown_table(catalog, workdir):
    service, _ = catalog
    load_blocks(service, workdir, blocks=2)

    worker = CompactionWorker(service, Metadata.get, small_config())

    with pytest.raises(ValueError):
        worker.compact(table="missing")


def test_manual_compact_requires_database_when_ambiguous(catalog, workdir):
    service, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))
    service.execute(CreateDatabase(name="db2", location=str(workdir / "db2")))

    worker = CompactionWorker(service, Metadata.get, small_config())

    with pytest.raises(ValueError):
        worker.compact()


def test_no_compaction_with_few_files(catalog, workdir):
    service, _ = catalog
    load_blocks(service, workdir, blocks=2)

    worker = CompactionWorker(service, Metadata.get, small_config())
    stats = worker.run_once()

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert stats["tables_compacted"] == 0
    assert len(table.files) == 2


def test_grace_keeps_old_files(catalog, workdir):
    service, _ = catalog
    load_blocks(service, workdir, blocks=5)

    worker = CompactionWorker(
        service, Metadata.get, small_config(grace_seconds=3600)
    )
    worker.run_once()

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert len(table.files) == 1

    # old files are still present (grace), the manifest is already new
    assert len(list(Path(table.location).glob("*.parquet"))) == 6


def test_apply_compaction_rejects_stale_manifest(catalog, workdir):
    service, _ = catalog
    load_blocks(service, workdir, blocks=5)

    applied = service.apply_compaction(
        "db1",
        DEFAULT_SCHEMA,
        "events",
        ["missing.parquet"],
        ["merged-x.parquet"],
    )

    assert applied is False


def test_external_table_without_manifest_is_skipped(catalog, workdir):
    service, _ = catalog
    service.execute(CreateDatabase(name="db1", location=str(workdir / "db1")))

    folder = workdir / "external"
    folder.mkdir()
    con = duckdb.connect(":memory:")
    for index in range(5):
        con.execute(
            f"copy (select {index} as id) to ? (format parquet)",
            [str(folder / f"part-{index}.parquet")],
        )
    con.close()

    from mdtpdb.catalog.api.commands import RegisterTable

    service.execute(RegisterTable(parts=["ext"], location=str(folder)))

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "ext")
    assert table.files == []

    worker = CompactionWorker(service, Metadata.get, small_config())
    stats = worker.run_once()

    assert stats["tables_compacted"] == 0
    assert len(list(folder.glob("*.parquet"))) == 5


def test_compaction_stops_at_run_deadline(catalog, workdir, monkeypatch):
    service, _ = catalog
    load_blocks(service, workdir, blocks=5)
    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    before = list(table.files)

    import mdtpdb.storage.compaction.worker as compaction_module

    clock = iter([0.0, 2.0, 2.1, 2.2])
    monkeypatch.setattr(
        compaction_module.time, "monotonic", lambda: next(clock)
    )

    worker = CompactionWorker(
        service,
        Metadata.get,
        small_config(max_run_seconds=1),
    )
    worker.run_once()

    assert worker.status_snapshot()["last_status"] == "timeout"
    assert table.files == before


def test_background_compaction_defers_while_dml_pending(catalog, workdir):
    service, _ = catalog
    load_blocks(service, workdir, blocks=5)
    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    before = list(table.files)

    worker = CompactionWorker(
        service,
        Metadata.get,
        small_config(defer_if_dml_pending=True),
        dml_pending=lambda: True,
    )
    worker.run_once()

    status = worker.status_snapshot()
    assert status["last_status"] == "deferred"
    assert status["deferred_runs"] == 1
    assert status["last_defer_reason"] == "permanent DML queue is not empty"
    assert table.files == before

def load_partitioned_blocks(service, workdir, blocks: int = 3):
    service.execute(
        CreateDatabase(name="db1", location=str(workdir / "db1"))
    )
    service.execute(
        parse_command(
            "CREATE TABLE events (event_date DATE, id BIGINT) "
            "PARTITION BY RANGE (event_date)"
        ),
        database_hint="db1",
    )
    for name, lower, upper in (
        ("p2026_01", "2026-01-01", "2026-02-01"),
        ("p2026_02", "2026-02-01", "2026-03-01"),
    ):
        service.execute(
            parse_command(
                f"ALTER TABLE events ADD PARTITION {name} "
                f"FOR VALUES FROM ('{lower}') TO ('{upper}')"
            ),
            database_hint="db1",
        )

    for block in range(blocks):
        for month, partition in ((1, "p2026_01"), (2, "p2026_02")):
            service.ingest(
                ["events"],
                pa.table(
                    {
                        "event_date": pa.array(
                            [date(2026, month, 10)] * 2, type=pa.date32()
                        ),
                        "id": [
                            block * 2,
                            block * 2 + 1,
                        ],
                    }
                ),
                database_hint="db1",
                mode="append",
                operation_id=f"{partition}-{block}",
            )


def test_compaction_merges_each_partition(catalog, workdir):
    service, _ = catalog
    load_partitioned_blocks(service, workdir, blocks=3)

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert len(table.files) == 0
    assert len(table.partitions) == 2
    assert all(len(part.files) == 3 for part in table.partitions)
    folders = {
        part.name: Path(table.location)
        / (part.directory or f"partitions/{part.name}")
        for part in table.partitions
    }
    assert all(count_rows(folder) == 6 for folder in folders.values())

    worker = CompactionWorker(
        service, Metadata.get, small_config(min_files=2)
    )
    stats = worker.run_once()

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert stats["tables_compacted"] == 1
    assert stats["files_removed"] == 6
    assert stats["files_added"] == 2
    for partition in table.partitions:
        assert len(partition.files) == 1
        assert partition.files[0].startswith("merged-")
        assert partition.rows == 6
        folder = folders[partition.name]
        assert count_rows(folder) == 6
        assert partition.file_bytes == (folder / partition.files[0]).stat().st_size
        assert list(folder.glob("*.parquet")) == [
            folder / partition.files[0]
        ]


def test_manual_compact_partitioned_table(catalog, workdir):
    service, _ = catalog
    load_partitioned_blocks(service, workdir, blocks=2)

    worker = CompactionWorker(service, Metadata.get, small_config())
    result = worker.compact(table="events")

    assert result["compacted"] == 1
    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    assert all(len(part.files) == 1 for part in table.partitions)
    assert all(part.files[0].startswith("merged-") for part in table.partitions)


def test_apply_partition_compaction_rejects_missing_source(catalog, workdir):
    service, _ = catalog
    load_partitioned_blocks(service, workdir, blocks=2)

    applied = service.apply_partition_compaction(
        "db1",
        DEFAULT_SCHEMA,
        "events",
        "p2026_01",
        ["missing.parquet"],
        ["merged-x.parquet"],
    )

    assert applied is False

def test_compaction_views_include_partitions(catalog, workdir):
    service, _ = catalog
    load_partitioned_blocks(service, workdir, blocks=2)
    worker = CompactionWorker(
        service, Metadata.get, small_config(min_files=2)
    )

    rows = table_rows(Metadata.get(), worker)
    events = next(row for row in rows if row["table_name"] == "events")
    assert events["file_count"] == 4
    assert events["pending_gc_files"] == 0
    assert events["eligible"] is True

    files = [
        row for row in file_rows(Metadata.get(), worker)
        if row["table_name"] == "events"
    ]
    assert len(files) == 4
    assert all("partitions" in row["location"] for row in files)

def test_compaction_skips_leased_partition(catalog, workdir):
    service, _ = catalog
    load_partitioned_blocks(service, workdir, blocks=2)
    token = service.acquire_partition_lease(
        "db1",
        DEFAULT_SCHEMA,
        "events",
        "p2026_01",
        owner="test-dml",
    )
    try:
        worker = CompactionWorker(
            service, Metadata.get, small_config(min_files=2)
        )
        stats = worker.run_once()
    finally:
        service.release_partition_lease(token)

    table = Metadata.get().get_table("db1", DEFAULT_SCHEMA, "events")
    partitions = {part.name: part for part in table.partitions}
    assert stats["tables_compacted"] == 1
    assert len(partitions["p2026_01"].files) == 2
    assert len(partitions["p2026_02"].files) == 1
