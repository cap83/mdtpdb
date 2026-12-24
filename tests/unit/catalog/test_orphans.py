from types import SimpleNamespace

from mdtpdb.catalog.persistence.orphans import sweep_orphans


def test_sweep_removes_only_unreferenced_managed_files_and_staging(workdir):
    table_dir = workdir / "managed"
    table_dir.mkdir()
    (table_dir / "keep.parquet").write_bytes(b"keep")
    (table_dir / "orphan.parquet").write_bytes(b"orphan")
    (table_dir / ".temp.tmp").write_text("temp", encoding="utf-8")
    staging = table_dir / ".dml-staging" / "op"
    staging.mkdir(parents=True)
    (staging / "partial.parquet").write_bytes(b"partial")
    ingest = table_dir / ".ingest-staging" / "upload"
    ingest.mkdir(parents=True)
    (ingest / "partial.parquet").write_bytes(b"partial")
    repartition = table_dir / ".repartition-123"
    repartition.mkdir()
    (repartition / "staged.parquet").write_bytes(b"staged")
    reorder = table_dir / ".reorder-staging" / "op"
    reorder.mkdir(parents=True)
    (reorder / "sorted.parquet").write_bytes(b"sorted")

    external_dir = workdir / "external"
    external_dir.mkdir()
    (external_dir / "external.parquet").write_bytes(b"external")

    table = SimpleNamespace(
        location=str(table_dir),
        files=["keep.parquet"],
        partition_strategy=None,
        partitions=[],
    )
    external = SimpleNamespace(
        location=str(external_dir),
        files=[],
        partition_strategy=None,
        partitions=[],
    )
    schema = SimpleNamespace(tables={"managed": table, "external": external})
    database = SimpleNamespace(schemas={"public": schema})
    metadata = SimpleNamespace(databases={"main": database})

    stats = sweep_orphans(metadata)

    assert (table_dir / "keep.parquet").exists()
    assert not (table_dir / "orphan.parquet").exists()
    assert not (table_dir / ".temp.tmp").exists()
    assert not staging.parent.exists()
    assert not ingest.parent.exists()
    assert not repartition.exists()
    assert not reorder.parent.exists()
    assert (external_dir / "external.parquet").exists()
    assert stats["files_removed"] == 2
    assert stats["directories_removed"] == 4


def test_sweep_partitioned_table_keeps_referenced_partition_files(workdir):
    base = workdir / "partitioned"
    partition_dir = base / "partitions" / "p1"
    partition_dir.mkdir(parents=True)
    (partition_dir / "keep.parquet").write_bytes(b"keep")
    (partition_dir / "orphan.parquet").write_bytes(b"orphan")
    (base / ".dml-staging" / "op").mkdir(parents=True)
    (base / ".reorder-staging" / "op").mkdir(parents=True)

    partition = SimpleNamespace(
        name="p1",
        directory="partitions/p1",
        files=["keep.parquet"],
    )
    table = SimpleNamespace(
        location=str(base),
        files=[],
        partition_strategy="range",
        partitions=[partition],
    )
    schema = SimpleNamespace(tables={"events": table})
    database = SimpleNamespace(schemas={"public": schema})
    metadata = SimpleNamespace(databases={"main": database})

    stats = sweep_orphans(metadata)

    assert (partition_dir / "keep.parquet").exists()
    assert not (partition_dir / "orphan.parquet").exists()
    assert not (base / ".dml-staging").exists()
    assert not (base / ".reorder-staging").exists()
    assert stats["files_removed"] == 1
    assert stats["directories_removed"] == 2
