"""File-level predicate prefilter for permanent UPDATE/DELETE."""

from __future__ import annotations

import threading
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from mdtpdb.catalog.metadata.model import (
    ColumnMetadata,
    DatabaseMetadata,
    Metadata,
    SchemaMetadata,
    TableMetadata,
)
from mdtpdb.dml.workers.local_executor import LocalDmlExecutor
from mdtpdb.dml.scheduler.queue import DmlJob, parse_dml
from mdtpdb.sql.rewrite import RewriteError


def _metadata(root):
    Metadata.reset()
    metadata = Metadata.get()
    database = metadata.add_database(
        DatabaseMetadata(name="demo", location=str(root))
    )
    schema = database.add_schema(
        SchemaMetadata(database_id=database.id, name="public")
    )
    events = TableMetadata(
        schema_id=schema.id,
        name="events",
        location=str(root),
        files=["f0.parquet", "f1.parquet"],
    )
    events.add_column(
        ColumnMetadata(
            table_id=0,
            name="id",
            data_type="BIGINT",
            ordinal=0,
        )
    )
    events.add_column(
        ColumnMetadata(
            table_id=0,
            name="v",
            data_type="VARCHAR",
            ordinal=1,
        )
    )
    schema.add_table(events)
    other = TableMetadata(
        schema_id=schema.id,
        name="other",
        location=str(root / "other"),
        files=["o.parquet"],
    )
    other.add_column(
        ColumnMetadata(
            table_id=0,
            name="id",
            data_type="BIGINT",
            ordinal=0,
        )
    )
    schema.add_table(other)
    metadata.resolve_links()
    return metadata


def test_parse_dml_unwraps_parenthesized_insert_source(workdir):
    metadata = _metadata(workdir)

    spec = parse_dml(
        'INSERT INTO public.events ("id") '
        "(SELECT id FROM public.other) WAIT 30",
        metadata,
        None,
        "demo",
    )

    assert spec is not None
    assert spec.kind == "insert"
    assert spec.source is not None
    assert spec.source.sql().lower().startswith("select")
    assert spec.wait is True


def test_parse_dml_ignores_leading_dbt_comment(workdir):
    metadata = _metadata(workdir)

    spec = parse_dml(
        '/* {"app": "dbt", "node_id": "model.demo.events"} */\n'
        "DELETE FROM public.events WHERE id = 1 WAIT 30",
        metadata,
        None,
        "demo",
    )

    assert spec is not None
    assert spec.kind == "delete"
    assert spec.wait is True
    assert spec.wait_timeout == 30.0


def test_parse_reorder_dml(workdir):
    metadata = _metadata(workdir)
    spec = parse_dml(
        "ALTER TABLE public.events "
        "REORDER BY (id DESC, v ASC NULLS FIRST) WAIT 30",
        metadata,
        None,
        "demo",
    )
    assert spec is not None
    assert spec.kind == "reorder"
    assert spec.parts == ["demo", "public", "events"]
    assert spec.wait is True
    assert spec.wait_timeout == 30.0
    assert spec.order_by == [
        {"column": "id", "direction": "DESC", "nulls": "NULLS LAST"},
        {"column": "v", "direction": "ASC", "nulls": "NULLS FIRST"},
    ]


def test_parse_reorder_rejects_invalid_columns(workdir):
    metadata = _metadata(workdir)
    with pytest.raises(RewriteError) as exc:
        parse_dml(
            "ALTER TABLE public.events REORDER BY (missing)",
            metadata,
            None,
            "demo",
        )
    assert exc.value.code == "42703"

    with pytest.raises(RewriteError) as exc:
        parse_dml(
            "ALTER TABLE public.events REORDER BY (id + 1)",
            metadata,
            None,
            "demo",
        )
    assert exc.value.code == "0A000"


def test_parse_reorder_with_metadata_lock(workdir):
    metadata = _metadata(workdir)
    lock = threading.RLock()
    spec = parse_dml(
        "ALTER TABLE public.events REORDER BY (id DESC)",
        None,
        None,
        "demo",
        metadata_lock=lock,
        metadata_getter=lambda: metadata,
    )
    assert spec is not None
    assert spec.kind == "reorder"
    assert spec.parts == ["demo", "public", "events"]


def test_parse_dml_parses_before_metadata_lock(workdir, monkeypatch):
    from mdtpdb.dml.scheduler import queue as dml_queue

    metadata = _metadata(workdir)
    lock = threading.RLock()
    held = {"value": False}

    class TrackingLock:
        def __enter__(self):
            lock.acquire()
            held["value"] = True
            return self

        def __exit__(self, exc_type, exc, tb):
            held["value"] = False
            lock.release()
            return False

    original = dml_queue.sqlglot.parse_one

    def tracking_parse(*args, **kwargs):
        assert not held["value"], "large SQL parse must happen outside the catalog lock"
        return original(*args, **kwargs)

    monkeypatch.setattr(dml_queue.sqlglot, "parse_one", tracking_parse)
    spec = dml_queue.parse_dml(
        "INSERT INTO public.events VALUES (1)",
        None,
        None,
        "demo",
        metadata_lock=TrackingLock(),
        metadata_getter=lambda: metadata,
    )

    assert spec is not None
    assert spec.parts == ["demo", "public", "events"]
    assert held["value"] is False


def _write_files(root):
    for index in range(2):
        pq.write_table(
            pa.table(
                {
                    "id": [index, index + 10],
                    "v": [str(index), "x"],
                }
            ),
            root / f"f{index}.parquet",
        )
    (root / "other").mkdir()
    pq.write_table(
        pa.table({"id": [10]}),
        root / "other" / "o.parquet",
    )


def _matches(root, sql):
    metadata = _metadata(root)
    spec = parse_dml(sql, metadata, None, "demo")
    job = DmlJob(operation_id="op-1", spec=spec, user=None)
    executor = LocalDmlExecutor(lambda: metadata, file_prefilter=True)
    connection = duckdb.connect(":memory:")
    try:
        return executor._prefilter_file_names(
            connection,
            spec,
            job,
            {"f0.parquet": root / "f0.parquet", "f1.parquet": root / "f1.parquet"},
        )
    finally:
        connection.close()


def test_prefilter_finds_files_for_delete_and_update(workdir):
    _write_files(workdir)

    assert _matches(
        workdir,
        "delete from demo.public.events where id = 10",
    ) == {"f0.parquet"}
    assert _matches(
        workdir,
        "update demo.public.events set v = 'y' where id = 10",
    ) == {"f0.parquet"}
    assert _matches(
        workdir,
        "delete from public.events as e where e.id = 10",
    ) == {"f0.parquet"}


def test_prefilter_handles_using_and_update_from(workdir):
    _write_files(workdir)

    assert _matches(
        workdir,
        "delete from demo.public.events using demo.public.other as q "
        "where demo.public.events.id = q.id and q.id = 10",
    ) == {"f0.parquet"}
    assert _matches(
        workdir,
        "update demo.public.events set v = 'y' "
        "from demo.public.other o where events.id = o.id",
    ) == {"f0.parquet"}


def test_prefilter_can_be_disabled(workdir):
    _write_files(workdir)
    metadata = _metadata(workdir)
    spec = parse_dml(
        "delete from demo.public.events where id = 10",
        metadata,
        None,
        "demo",
    )
    job = DmlJob(operation_id="op-1", spec=spec, user=None)
    executor = LocalDmlExecutor(lambda: metadata, file_prefilter=False)
    connection = duckdb.connect(":memory:")
    try:
        assert executor._prefilter_file_names(
            connection,
            spec,
            job,
            {"f0.parquet": workdir / "f0.parquet"},
        ) is None
    finally:
        connection.close()
