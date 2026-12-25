# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL internal array type aliases from DBeaver DDL."""

from __future__ import annotations

from mdtpdb.catalog.api.commands import CreateTable, parse_command


DBEAVER_DDL = """CREATE TABLE public.mdtpdb_array_types_demo (
    id int8 NULL,
    bools _bool NULL,
    ints _int4 NULL,
    nums _numeric NULL,
    texts _text NULL,
    timestamptzs _timestamptz NULL,
    uuids _uuid NULL,
    jsons _json NULL
);"""


def test_dbeaver_underscore_array_types_become_arrays():
    command = parse_command(DBEAVER_DDL)
    assert isinstance(command, CreateTable)
    for expected in (
        "id BIGINT",
        "bools BOOLEAN[]",
        "ints INT[]",
        "nums DECIMAL[]",
        "texts TEXT[]",
        "timestamptzs TIMESTAMPTZ[]",
        "uuids UUID[]",
        "jsons JSON[]",
    ):
        assert expected in command.columns_sql


def test_unknown_user_defined_type_is_not_rewritten():
    command = parse_command("CREATE TABLE public.t (value my_custom_type)")
    assert isinstance(command, CreateTable)
    assert "my_custom_type" in command.columns_sql.lower()


def test_underbar_user_type_names_become_arrays():
    command = parse_command(
        "CREATE TABLE public.t (m _mood, ms public._mood)"
    )
    assert isinstance(command, CreateTable)
    assert "m mood[]" in command.columns_sql
    assert "ms public.mood[]" in command.columns_sql
