from types import SimpleNamespace

import pytest

import mdtpdb.dml.workers.executor as executor_module
from mdtpdb.dml.workers.executor import DmlExecutor


def test_partitioned_dml_timeout_removes_staging(workdir, monkeypatch):
    monkeypatch.setattr(
        executor_module,
        "encode_metadata",
        lambda metadata: {},
    )
    staging = workdir / ".dml-staging" / "op-1"
    staging.mkdir(parents=True)
    (staging / "partial.parquet").write_bytes(b"partial")
    spec = SimpleNamespace(
        kind="delete",
        sql="delete from events where user_id = 1",
        database="demo",
        schema="public",
        table="events",
        parts=["demo", "public", "events"],
    )
    job = SimpleNamespace(
        operation_id="op-1",
        spec=spec,
        user="admin",
    )
    table = SimpleNamespace(
        location=str(workdir),
        partition_strategy="range",
        files=[],
        partitions=[
            SimpleNamespace(
                name="p1",
                files=["a.parquet"],
                directory="partitions/p1",
            )
        ],
    )
    catalog = SimpleNamespace(
        acquire_partition_lease=lambda *args, **kwargs: "lease-1",
        release_partition_lease=lambda token: None,
    )

    class _TimeoutWorker:
        def execute_partitioned_dml(self, **kwargs):
            raise RuntimeError("DML worker timeout")

    executor = DmlExecutor(
        lambda: object(),
        catalog=catalog,
        insert_worker=_TimeoutWorker(),
    )
    executor.partitioned_dml_candidates = lambda job, table: [
        SimpleNamespace(name="p1", files=["a.parquet"])
    ]

    with pytest.raises(RuntimeError, match="timeout"):
        executor._try_remote_partitioned_dml(job, table)

    assert not staging.exists()


def test_partitioned_dml_retains_old_files_while_readers_active(
    workdir,
    monkeypatch,
):
    monkeypatch.setattr(
        executor_module,
        "encode_metadata",
        lambda metadata: {},
    )
    partition_folder = workdir / "partitions" / "p1"
    partition_folder.mkdir(parents=True)
    old_file = partition_folder / "old.parquet"
    old_file.write_bytes(b"old")
    staging = workdir / ".dml-staging" / "op-1"
    staging.mkdir(parents=True)
    spec = SimpleNamespace(
        kind="delete",
        sql="delete from events where user_id = 1",
        database="demo",
        schema="public",
        table="events",
        parts=["demo", "public", "events"],
    )
    job = SimpleNamespace(operation_id="op-1", spec=spec, user="admin")
    table = SimpleNamespace(
        location=str(workdir),
        partition_strategy="range",
        files=[],
        partitions=[
            SimpleNamespace(
                name="p1",
                files=["old.parquet"],
                directory="partitions/p1",
            )
        ],
    )
    catalog = SimpleNamespace(
        acquire_partition_lease=lambda *args, **kwargs: "lease-1",
        release_partition_lease=lambda token: None,
        replace_partition_files=lambda *args, **kwargs: {},
        can_delete_data=lambda: False,
    )

    class _Worker:
        def execute_partitioned_dml(self, **kwargs):
            return {
                "already_applied": False,
                "rows": 1,
                "replacements": [
                    {
                        "partition": "p1",
                        "expected_files": ["old.parquet"],
                        "new_files": ["new.parquet"],
                        "staged_files": [],
                        "rows": 0,
                        "file_bytes": 0,
                        "old_files": ["old.parquet"],
                    }
                ],
                "staging": str(staging),
            }

    executor = DmlExecutor(
        lambda: object(),
        catalog=catalog,
        insert_worker=_Worker(),
    )
    executor.partitioned_dml_candidates = lambda job, table: [
        SimpleNamespace(name="p1", files=["old.parquet"])
    ]

    assert executor._try_remote_partitioned_dml(job, table) == 1
    assert old_file.exists()


def test_dml_table_lookup_is_case_insensitive():
    table = SimpleNamespace(name="Orders")
    metadata = SimpleNamespace(
        databases={
            "Demo": SimpleNamespace(
                name="Demo",
                schemas={
                    "Public": SimpleNamespace(
                        name="Public",
                        tables={"Orders": table},
                    )
                },
            )
        }
    )
    executor = DmlExecutor(lambda: metadata, catalog=object())

    assert executor._dml_table(["demo", "public", "orders"]) is table
    assert executor._dml_table(["missing", "public", "orders"]) is None
