# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Case-insensitive DML table lookup shared by coordinator and workers."""

from __future__ import annotations


def find_dml_table(metadata, parts: list[str]):
    db = metadata.databases.get(parts[0])
    if db is None:
        db = next(
            (
                candidate
                for candidate in metadata.databases.values()
                if candidate.name.lower() == parts[0].lower()
            ),
            None,
        )
    if db is None:
        return None
    schema = db.schemas.get(parts[1])
    if schema is None:
        schema = next(
            (
                candidate
                for candidate in db.schemas.values()
                if candidate.name.lower() == parts[1].lower()
            ),
            None,
        )
    if schema is None:
        return None
    return schema.tables.get(parts[2]) or next(
        (
            candidate
            for candidate in schema.tables.values()
            if candidate.name.lower() == parts[2].lower()
        ),
        None,
    )
