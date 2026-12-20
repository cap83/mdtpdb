# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL wire frontend.

Public entry points are the listener (:class:`MdtpPostgresServer`) and the
per-client connection class (:class:`MdtpPostgresConnection`).

The implementation is split into:

- ``server.py`` / ``connection.py`` — main classes;
- ``handlers/`` — connection workflow handlers;
- ``parsing.py`` / ``text.py`` / ``catalog_source.py`` — shared helpers;
- ``proxy.py`` — plaintext/TLS frontend proxy and CancelRequest handling.
"""

from mdtpdb.protocols.postgres.connection import MdtpPostgresConnection
from mdtpdb.protocols.postgres.server import MdtpPostgresServer

__all__ = ["MdtpPostgresConnection", "MdtpPostgresServer"]
