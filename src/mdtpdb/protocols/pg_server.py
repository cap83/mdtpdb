"""PostgreSQL wire frontend compatibility facade.

The implementation is split across focused modules:

- ``pg_backend`` — connection and listener classes;
- ``pg_connection``, ``pg_query``, ``pg_describe``, ``pg_session`` — connection
  workflow mixins;
- ``pg_roles``, ``pg_admin``, ``pg_info``, ``pg_introspection``, ``pg_catalog``
  — command handler groups;
- ``pg_parsing`` / ``pg_text`` — shared parsing and protocol helpers.

This module keeps the historical import surface used by the server and tests.
"""

from mdtpdb.protocols.pg_backend import (
    MdtpPostgresConnection,
    MdtpPostgresServer,
    _free_loopback_port,
)
from mdtpdb.protocols.pg_info import _info_call
from mdtpdb.protocols.pg_parsing import (
    _backup_metadata_call,
    _cancel_target,
    _default_privileges_call,
    _import_call,
    _is_client_setting,
    _is_comment_only,
    _kill_target,
    _query_call,
    _show_setting,
    catalog_fallback_table,
)
from mdtpdb.protocols.pg_roles import _role_command
from mdtpdb.protocols.pg_session import _is_plain_dml

__all__ = [
    "MdtpPostgresConnection",
    "MdtpPostgresServer",
    "_free_loopback_port",
    "_info_call",
    "_role_command",
    "_is_plain_dml",
    "_backup_metadata_call",
    "_cancel_target",
    "_default_privileges_call",
    "_import_call",
    "_is_client_setting",
    "_is_comment_only",
    "_kill_target",
    "_query_call",
    "_show_setting",
    "catalog_fallback_table",
]
