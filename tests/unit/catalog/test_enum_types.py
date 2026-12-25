# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import duckdb
import pytest

from mdtpdb.catalog.api.commands import CreateDatabase, parse_command
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.catalog.operations.service import CatalogService
from mdtpdb.catalog.persistence.duckdb_repository import (
    DuckDBMetadataRepository,
)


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
    try:
        service.execute(
            CreateDatabase(name="main", location=str(workdir / "main"))
        )
        yield service
    finally:
        con.close()


def test_create_type_is_persisted_and_has_array_oid(catalog):
    catalog.execute(parse_command(
        "CREATE TYPE mood AS ENUM ('sad', 'ok', 'happy')"
    ))
    schema = Metadata.get().get_schema("main", "public")
    enum_type = schema.enum_types["mood"]
    assert enum_type.labels == ["sad", "ok", "happy"]
    assert enum_type.oid >= 16384
    assert enum_type.array_oid > enum_type.oid
    assert Metadata.get().enum_types == [enum_type]


def test_enum_duplicate_name_and_labels(catalog):
    catalog.execute(parse_command("CREATE TYPE mood AS ENUM ('a', 'b')"))
    catalog.execute(parse_command(
        "CREATE TYPE IF NOT EXISTS mood AS ENUM ('x')"
    ))
    with pytest.raises(CatalogError):
        catalog.execute(parse_command("CREATE TYPE mood AS ENUM ('x')"))
    with pytest.raises(CatalogError):
        catalog.execute(parse_command("CREATE TYPE bad AS ENUM ('a', 'a')"))


def test_create_table_with_named_and_inline_enum(catalog):
    catalog.execute(parse_command("CREATE TYPE mood AS ENUM ('a', 'b')"))
    catalog.execute(parse_command(
        "CREATE TABLE public.t (id INTEGER, m mood, e ENUM('x', 'y'))"
    ))
    schema = Metadata.get().get_schema("main", "public")
    table = schema.tables["t"]
    types = {column.name: column.data_type for column in table.columns}
    assert types["m"] == "ENUM('a', 'b')"
    assert types["e"] == "ENUM('x', 'y')"
    assert "mood" in schema.enum_types
    auto_types = [
        enum_type
        for enum_type in schema.enum_types.values()
        if enum_type.labels == ["x", "y"]
    ]
    assert len(auto_types) == 1
    assert auto_types[0].name.startswith("enum_")


def test_alter_type_add_value_rewrites_columns(catalog):
    catalog.execute(parse_command("CREATE TYPE mood AS ENUM ('a', 'b')"))
    catalog.execute(parse_command("CREATE TABLE public.t (m mood)"))
    catalog.execute(parse_command(
        "ALTER TYPE mood ADD VALUE 'c' AFTER 'a'"
    ))
    schema = Metadata.get().get_schema("main", "public")
    assert schema.enum_types["mood"].labels == ["a", "c", "b"]
    assert schema.tables["t"].columns[0].data_type == "ENUM('a', 'c', 'b')"


def test_drop_type_rejects_used_type_and_removes_unused(catalog):
    catalog.execute(parse_command("CREATE TYPE mood AS ENUM ('a', 'b')"))
    catalog.execute(parse_command("CREATE TABLE public.t (m mood)"))
    with pytest.raises(CatalogError):
        catalog.execute(parse_command("DROP TYPE mood"))
    catalog.execute(parse_command("CREATE TYPE unused AS ENUM ('x')"))
    catalog.execute(parse_command("DROP TYPE unused"))
    schema = Metadata.get().get_schema("main", "public")
    assert "unused" not in schema.enum_types


def test_parse_enum_commands_with_quoted_labels_and_positions():
    create = parse_command(
        "CREATE TYPE IF NOT EXISTS public.m AS ENUM ('a,b', 'a''b')"
    )
    assert create.labels == ["a,b", "a'b"]
    alter = parse_command(
        "ALTER TYPE m ADD VALUE IF NOT EXISTS 'z' BEFORE 'a'"
    )
    assert alter.position == "before"
    assert alter.relative == "a"
