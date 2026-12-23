# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL query dispatch facade.

The PostgreSQL compatibility state machine lives in
:mod:`mdtpdb.protocols.postgres.sql_frontend`. This module is the connection
mixin contract and contains no SQL dispatch logic itself.
"""

from __future__ import annotations

from typing import Callable

from mdtpdb.protocols.postgres.sql_frontend import handle_pg_query


class QueryCommandMixin:
    """Connection mixin delegating to the PostgreSQL SQL frontend."""

    def _handle_query(
        self,
        sql: str,
        callback: Callable[..., None] = lambda *a, **k: None,
        **kwargs,
    ) -> None:
        handle_pg_query(self, sql, callback, **kwargs)
