# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Parsing of the mdp_get_ddl admin SQL function."""

from __future__ import annotations

from mdtpdb.sql.admin import AdminSqlCall, AdminSqlExecutor, parse_admin_call


def test_get_ddl_call_is_parsed():
    call = parse_admin_call("SELECT mdp_get_ddl('public.types');")
    assert call == AdminSqlCall(
        "mdp_get_ddl",
        {"object": "public.types", "alias": None},
    )


def test_get_ddl_call_accepts_star_from_alias_and_script_alias():
    call = parse_admin_call(
        "SELECT * FROM mdp_get_ddl('main.public.types') AS ddl"
    )
    assert call is not None
    assert call.args["object"] == "main.public.types"
    assert call.args["alias"] == "ddl"
    assert AdminSqlExecutor(None).schema(call).names == ["ddl"]

    call = parse_admin_call(
        'SELECT mdp_script_ddl(\'public.types\') AS "Script"'
    )
    assert call is not None
    assert call.name == "mdp_get_ddl"
    assert call.args["alias"] == "Script"
    assert AdminSqlExecutor(None).schema(call).names == ["Script"]


def test_get_ddl_call_decodes_quoted_string():
    call = parse_admin_call(
        "SELECT mdp_get_ddl('public.a''b')"
    )
    assert call is not None
    assert call.args["object"] == "public.a'b"
    assert call.args["alias"] is None


def test_cancel_dml_call_is_parsed():
    call = parse_admin_call(
        "SELECT * FROM mdp_cancel_dml('dml_0123456789abcdef')"
    )
    assert call == AdminSqlCall(
        "mdp_cancel_dml",
        {"operation_id": "dml_0123456789abcdef"},
    )
    assert AdminSqlExecutor(None).schema(call).names == [
        "operation_id",
        "cancelled",
        "status",
        "error",
    ]
