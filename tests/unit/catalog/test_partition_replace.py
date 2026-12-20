# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import datetime
from pathlib import Path

import duckdb
import pyarrow as pa
import pytest

from mdtpdb.catalog.api.commands import (
    AlterPartition,
    CreateDatabase,
    parse_command,
)
from mdtpdb.catalog.api.protocol import decode_command, encode_command
from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.catalog.operations.service import CatalogError, CatalogService
from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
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


def _create_range(service):
    service.execute(
        parse_command(
            "CREATE TABLE events (event_date DATE, id BIGINT) "
            "PARTITION BY RANGE (event_date)"
        ),
        database_hint="main",
    )
    service.execute(
        parse_command(
            "ALTER TABLE events ADD PARTITION p2026_01 "
            "FOR VALUES FROM ('2026-01-01') TO ('2026-02-01')"
        ),
        database_hint="main",
    )
    service.execute(
        parse_command(
            "ALTER TABLE events ADD PARTITION p2026_02 "
            "FOR VALUES FROM ('2026-02-01') TO ('2026-03-01')"
        ),
        database_hint="main",
    )


def _ingest(service, table, rows, operation_id):
    data = pa.table(
        {
            "event_date": pa.array(
                [row[0] for row in rows], type=pa.date32()
            ),
            "id": pa.array([row[1] for row in rows], type=pa.int64()),
        }
    )
    service.ingest(
        [table],
        data,
        database_hint="main",
        mode="append",
        operation_id=operation_id,
    )


def _create_buffer(service, name, rows, operation_id):
    service.execute(
        parse_command(
            f"CREATE TABLE {name} (event_date DATE, id BIGINT)"
        ),
        database_hint="main",
    )
    _ingest(service, name, rows, operation_id)


def _ids(con, sql):
    return con.execute(
        rewrite_sql(sql, Metadata.get(), SessionContext(database="main"))
    ).fetchall()


def test_replace_attach_parse_and_protocol_roundtrip():
    replace = parse_command(
        "ALTER TABLE events REPLACE PARTITION p2026_01 "
        "FROM TABLE staging.events_buf"
    )
    attach = parse_command(
        "ALTER TABLE events ATTACH PARTITION p2026_03 "
        "FOR VALUES FROM ('2026-03-01') TO ('2026-04-01') "
        "FROM TABLE staging.events_buf"
    )
    exchange = parse_command(
        "ALTER TABLE events EXCHANGE PARTITION p2026_01 "
        "WITH TABLE staging.events_buf"
    )
    assert isinstance(replace, AlterPartition)
    assert replace.action == "replace"
    assert replace.source_parts == ["staging", "events_buf"]
    assert isinstance(attach, AlterPartition)
    assert attach.action == "attach"
    assert attach.lower == "2026-03-01"
    assert attach.upper == "2026-04-01"
    assert attach.source_parts == ["staging", "events_buf"]
    assert isinstance(exchange, AlterPartition)
    assert exchange.action == "exchange"
    assert exchange.source_parts == ["staging", "events_buf"]

    for command in (replace, attach, exchange):
        assert decode_command(encode_command(command)) == command


def test_replace_partition_from_buffer(catalog):
    service, con = catalog
    _create_range(service)
    _ingest(
        service,
        "events",
        [
            (datetime.date(2026, 1, 10), 1),
            (datetime.date(2026, 2, 10), 2),
        ],
        "target",
    )
    _create_buffer(
        service,
        "events_buf",
        [
            (datetime.date(2026, 1, 5), 10),
            (datetime.date(2026, 1, 6), 11),
        ],
        "buffer",
    )
    service.execute(
        parse_command(
            "ALTER TABLE events REPLACE PARTITION p2026_01 "
            "FROM TABLE events_buf"
        ),
        database_hint="main",
    )
    table = Metadata.get().get_table("main", "public", "events")
    jan = next(part for part in table.partitions if part.name == "p2026_01")
    feb = next(part for part in table.partitions if part.name == "p2026_02")
    assert jan.rows == 2 and jan.files
    assert feb.rows == 1 and feb.files
    assert _ids(
        con,
        "SELECT id FROM events WHERE event_date < DATE '2026-02-01' "
        "ORDER BY id",
    ) == [(10,), (11,)]
    # The buffer stays available for inspection/retry; the caller can truncate it.
    assert Metadata.get().get_table("main", "public", "events_buf").files
    with pytest.raises(CatalogError, match="do not fit"):
        service.execute(
            parse_command(
                "ALTER TABLE events REPLACE PARTITION p2026_02 "
                "FROM TABLE events_buf"
            ),
            database_hint="main",
        )


def test_attach_partition_from_buffer(catalog):
    service, con = catalog
    _create_range(service)
    _create_buffer(
        service,
        "events_buf",
        [(datetime.date(2026, 3, 10), 30)],
        "buffer",
    )
    service.execute(
        parse_command(
            "ALTER TABLE events ATTACH PARTITION p2026_03 "
            "FOR VALUES FROM ('2026-03-01') TO ('2026-04-01') "
            "FROM TABLE events_buf"
        ),
        database_hint="main",
    )
    table = Metadata.get().get_table("main", "public", "events")
    march = next(part for part in table.partitions if part.name == "p2026_03")
    assert march.rows == 1 and march.files
    assert _ids(
        con,
        "SELECT id FROM events WHERE event_date >= DATE '2026-03-01' "
        "AND event_date < DATE '2026-04-01'",
    ) == [(30,)]
    with pytest.raises(CatalogError, match="already exists"):
        service.execute(
            parse_command(
                "ALTER TABLE events ATTACH PARTITION p2026_03 "
                "FOR VALUES FROM ('2026-03-01') TO ('2026-04-01') "
                "FROM TABLE events_buf"
            ),
            database_hint="main",
        )


def test_attach_list_partition_from_buffer(catalog):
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
            "CREATE TABLE regions_buf (region TEXT, id BIGINT)"
        ),
        database_hint="main",
    )
    service.ingest(
        ["regions_buf"],
        pa.table(
            {
                "region": pa.array(["eu", "uk"], type=pa.string()),
                "id": pa.array([1, 2], type=pa.int64()),
            }
        ),
        database_hint="main",
        mode="append",
        operation_id="regions-buffer",
    )
    service.execute(
        parse_command(
            "ALTER TABLE regions ATTACH PARTITION p_eu "
            "FOR VALUES IN ('eu', 'uk') FROM TABLE regions_buf"
        ),
        database_hint="main",
    )
    assert _ids(
        con,
        "SELECT region, id FROM regions ORDER BY id",
    ) == [("eu", 1), ("uk", 2)]


def test_exchange_partition_with_buffer(catalog):
    service, con = catalog
    _create_range(service)
    _ingest(
        service,
        "events",
        [
            (datetime.date(2026, 1, 10), 1),
            (datetime.date(2026, 2, 10), 2),
        ],
        "target",
    )
    _create_buffer(
        service,
        "events_buf",
        [
            (datetime.date(2026, 1, 5), 10),
            (datetime.date(2026, 1, 6), 11),
        ],
        "buffer",
    )
    service.execute(
        parse_command(
            "ALTER TABLE events EXCHANGE PARTITION p2026_01 "
            "WITH TABLE events_buf"
        ),
        database_hint="main",
    )
    assert _ids(
        con,
        "SELECT id FROM events WHERE event_date < DATE '2026-02-01' "
        "ORDER BY id",
    ) == [(10,), (11,)]
    assert _ids(
        con,
        "SELECT id FROM events_buf ORDER BY id",
    ) == [(1,)]
    event_partitions = Metadata.get().get_table(
        "main", "public", "events"
    ).partitions
    jan = next(part for part in event_partitions if part.name == "p2026_01")
    assert jan.rows == 2
    assert jan.files
    buffer = Metadata.get().get_table("main", "public", "events_buf")
    assert buffer.files
    # The exchange is reversible: exchanging again restores the original data.
    service.execute(
        parse_command(
            "ALTER TABLE events EXCHANGE PARTITION p2026_01 "
            "WITH TABLE events_buf"
        ),
        database_hint="main",
    )
    assert _ids(
        con,
        "SELECT id FROM events WHERE event_date < DATE '2026-02-01' "
        "ORDER BY id",
    ) == [(1,)]
    assert _ids(
        con,
        "SELECT id FROM events_buf ORDER BY id",
    ) == [(10,), (11,)]
