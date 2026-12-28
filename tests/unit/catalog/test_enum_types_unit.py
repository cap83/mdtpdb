# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import duckdb
import pytest

from mdtpdb.catalog.api.commands import CreateDatabase, parse_command
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.enum_types import EnumTypeRef, EnumTypeRegistrar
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
    schema = Metadata.get().get_schema("main", "mdp")
    enum_type = schema.enum_types["mood"]
    assert enum_type.labels == ["sad", "ok", "happy"]
    assert enum_type.oid >= 16384
    assert enum_type.array_oid > enum_type.oid
    assert Metadata.get().enum_types == [enum_type]

    catalog.execute(parse_command(
        "CREATE TYPE public.explicit_enum AS ENUM ('x', 'y')"
    ))
    public_schema = Metadata.get().get_schema("main", "public")
    assert "explicit_enum" in schema.enum_types
    assert "explicit_enum" not in public_schema.enum_types


def test_enum_duplicate_name_and_labels(catalog):
    catalog.execute(parse_command("CREATE TYPE mood AS ENUM ('a', 'b')"))
    catalog.execute(parse_command(
        "CREATE TYPE IF NOT EXISTS mood AS ENUM ('x')"
    ))
    with pytest.raises(CatalogError):
        catalog.execute(parse_command("CREATE TYPE mood AS ENUM ('x')"))
    with pytest.raises(CatalogError):
        catalog.execute(parse_command("CREATE TYPE bad AS ENUM ('a', 'a')"))
    with pytest.raises(CatalogError):
        catalog.execute(parse_command("CREATE TYPE uint4 AS ENUM ('a')"))


def test_create_table_with_named_and_inline_enum(catalog):
    catalog.execute(parse_command("CREATE TYPE mood AS ENUM ('a', 'b')"))
    catalog.execute(parse_command(
        "CREATE TABLE public.t (id INTEGER, m mood, e ENUM('x', 'y'))"
    ))
    schema = Metadata.get().get_schema("main", "public")
    system_schema = Metadata.get().get_schema("main", "mdp")
    table = schema.tables["t"]
    types = {column.name: column.data_type for column in table.columns}
    assert types["m"] == "ENUM('a', 'b')"
    assert types["e"] == "ENUM('x', 'y')"
    assert "mood" in system_schema.enum_types
    auto_types = [
        enum_type
        for enum_type in system_schema.enum_types.values()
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
    system_schema = Metadata.get().get_schema("main", "mdp")
    assert system_schema.enum_types["mood"].labels == ["a", "c", "b"]
    assert schema.tables["t"].columns[0].data_type == "ENUM('a', 'c', 'b')"


def test_drop_type_rejects_used_type_and_removes_unused(catalog):
    catalog.execute(parse_command("CREATE TYPE mood AS ENUM ('a', 'b')"))
    catalog.execute(parse_command("CREATE TABLE public.t (m mood)"))
    with pytest.raises(CatalogError):
        catalog.execute(parse_command("DROP TYPE mood"))
    catalog.execute(parse_command("CREATE TYPE unused AS ENUM ('x')"))
    catalog.execute(parse_command("DROP TYPE unused"))
    system_schema = Metadata.get().get_schema("main", "mdp")
    assert "unused" not in system_schema.enum_types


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


def test_drop_system_schema_is_rejected(catalog):
    with pytest.raises(CatalogError):
        catalog.execute(parse_command("DROP SCHEMA mdp CASCADE"))


def test_legacy_public_enum_moves_to_system_schema(catalog):
    from mdtpdb.catalog.operations.system_schema import ensure_system_types

    catalog.execute(parse_command("CREATE TYPE legacy_mood AS ENUM ('a', 'b')"))
    public = Metadata.get().get_schema("main", "public")
    system = Metadata.get().get_schema("main", "mdp")
    enum_type = system.enum_types.pop("legacy_mood")
    public.add_enum_type(enum_type)
    assert ensure_system_types(catalog) is True
    assert "legacy_mood" in system.enum_types
    assert "legacy_mood" not in public.enum_types

class _RecordingConnection:
    def __init__(self):
        self.statements = []

    def execute(self, sql):
        self.statements.append(sql)


def _enum_ref(name="mood", labels=("sad", "ok", "happy")):
    return EnumTypeRef(
        database_name="main",
        schema_name="mdp",
        name=name,
        oid=16384,
        array_oid=16385,
        labels=tuple(labels),
    )


def test_enum_registrar_skips_unchanged_slice():
    connection = _RecordingConnection()
    registrar = EnumTypeRegistrar()
    refs = [_enum_ref()]

    assert registrar.ensure(connection, refs) is True
    installed = list(connection.statements)
    assert installed

    assert registrar.ensure(connection, refs) is False
    assert connection.statements == installed

    changed = [_enum_ref(labels=("sad", "ok", "happy", "ecstatic"))]
    assert registrar.ensure(connection, changed) is True
    assert len(connection.statements) > len(installed)


def test_enum_registrar_reinstalls_for_new_connection():
    refs = [_enum_ref()]
    registrar = EnumTypeRegistrar()
    first = _RecordingConnection()
    second = _RecordingConnection()

    assert registrar.ensure(first, refs) is True
    assert registrar.ensure(first, refs) is False
    assert registrar.ensure(second, refs) is True


def test_enum_registrar_detects_removed_or_reordered_types():
    connection = _RecordingConnection()
    registrar = EnumTypeRegistrar()
    first = _enum_ref("mood", ("sad", "ok"))
    second = _enum_ref("size", ("small", "large"))

    assert registrar.ensure(connection, [first, second]) is True
    assert registrar.ensure(connection, [second, first]) is True
    assert registrar.ensure(connection, [first]) is True

def test_enum_registrar_accepts_single_pass_iterable():
    connection = _RecordingConnection()
    registrar = EnumTypeRegistrar()
    refs = [_enum_ref()]

    assert registrar.ensure(connection, (item for item in refs)) is True
    assert registrar.ensure(connection, (item for item in refs)) is False
