# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server-side DDL scripting from catalog metadata."""

from __future__ import annotations

import pytest

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.model import (
    ColumnMetadata,
    DatabaseMetadata,
    Metadata,
    SchemaMetadata,
    TableMetadata,
    ViewMetadata,
)
from mdtpdb.catalog.operations.scripting import CatalogScriptingService


class _FakeCatalog:
    default_schema = "public"

    def _database(self, hint):
        return Metadata.get().get_database("main")


@pytest.fixture
def catalog_metadata():
    Metadata.reset()
    metadata = Metadata.get()
    db = metadata.add_database(
        DatabaseMetadata(name="main", location="/data/main")
    )
    schema = db.add_schema(SchemaMetadata(database_id=db.id, name="public"))
    columns = [
        ("bools", "BOOLEAN[]"),
        ("ints", "INTEGER[]"),
        ("bigs", "BIGINT[]"),
        ("nums", "DECIMAL(10,2)[]"),
        ("texts", "VARCHAR[]"),
        ("dates", "DATE[]"),
        ("timestamps", "TIMESTAMPTZ[]"),
        ("uuids", "UUID[]"),
        ("jsons", "JSON[]"),
        ("nested", "INTEGER[][]"),
    ]
    table = TableMetadata(
        schema_id=schema.id,
        name="types",
        location="/data/main/public/types",
        files=["empty.parquet"],
    )
    for index, (name, data_type) in enumerate(columns):
        table.add_column(
            ColumnMetadata(
                table_id=0,
                name=name,
                data_type=data_type,
                ordinal=index,
            )
        )
    schema.add_table(table)
    schema.add_view(
        ViewMetadata(
            schema_id=schema.id,
            name="v_types",
            sql="SELECT id FROM public.types",
        )
    )
    external = TableMetadata(
        schema_id=schema.id,
        name="external",
        location="/data/external",
        tags=["raw", "daily"],
    )
    external.add_column(
        ColumnMetadata(
            table_id=0,
            name="id",
            data_type="BIGINT",
            ordinal=0,
        )
    )
    schema.add_table(external)
    partitioned = TableMetadata(
        schema_id=schema.id,
        name="events",
        location="/data/main/public/events",
        partition_strategy="range",
        partition_column="event_date",
        partition_interval="1 month",
        partition_retention="12 months",
    )
    partitioned.add_column(
        ColumnMetadata(
            table_id=0,
            name="event_date",
            data_type="DATE",
            ordinal=0,
        )
    )
    schema.add_table(partitioned)
    return CatalogScriptingService(_FakeCatalog())


def test_table_ddl_uses_catalog_array_types(catalog_metadata):
    ddl = catalog_metadata.get_ddl("public.types")
    assert 'CREATE TABLE "main"."public"."types" (' in ddl
    for expected in (
        '"bools" BOOLEAN[]',
        '"ints" INTEGER[]',
        '"bigs" BIGINT[]',
        '"nums" DECIMAL(10,2)[]',
        '"texts" VARCHAR[]',
        '"dates" DATE[]',
        '"timestamps" TIMESTAMPTZ[]',
        '"uuids" UUID[]',
        '"jsons" JSON[]',
        '"nested" INTEGER[][]',
    ):
        assert expected in ddl
    assert "_int4" not in ddl
    assert "ARRAY" not in ddl


def test_view_ddl(catalog_metadata):
    assert catalog_metadata.get_ddl(
        "main.public.v_types"
    ) == 'CREATE VIEW "main"."public"."v_types" AS\nSELECT id FROM public.types;'


def test_external_table_ddl(catalog_metadata):
    assert catalog_metadata.get_ddl("public.external") == (
        'REGISTER TABLE "main"."public"."external" '
        "FROM '/data/external' TAGS ('raw', 'daily');"
    )


def test_partitioned_table_ddl(catalog_metadata):
    ddl = catalog_metadata.get_ddl("public.events")
    assert 'CREATE TABLE "main"."public"."events" (' in ddl
    assert 'PARTITION BY RANGE ("event_date")' in ddl
    assert "SET PARTITION INTERVAL '1 month'" in ddl
    assert "SET PARTITION RETENTION '12 months'" in ddl


def test_unknown_object_is_an_error(catalog_metadata):
    with pytest.raises(CatalogError, match="not found"):
        catalog_metadata.get_ddl("public.missing")
