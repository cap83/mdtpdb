# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Flight SQL metadata and prepared-statement service.

The coordinator owns catalog metadata, sessions and query workers.  This
module turns Flight SQL protobuf requests into Arrow tables and prepared
statement handles; the Flight gateway only translates the wire RPCs.
"""

from __future__ import annotations

import contextlib
import datetime
import math
import re
import threading
import uuid
from dataclasses import dataclass
from decimal import Decimal

import duckdb
import pyarrow as pa
import sqlglot
from sqlglot import exp

from mdtpdb import __version__
from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.protocols.flight_sql import FlightSql_pb2 as fs
from mdtpdb.runtime.logger import log
from mdtpdb.protocols.flight_sql import Flight_pb2 as fp
from mdtpdb.protocols.flight_sql.parameter_schema import parameter_schema_bytes
from mdtpdb.protocols.flight_sql.protocol import (
    CLOSE_SESSION,
    GET_SESSION_OPTIONS,
    PREPARED_CLOSE,
    PREPARED_CREATE,
    SET_SESSION_OPTIONS,
    FlightSqlProtocolError,
    pack_any,
    unpack_any,
    unpack_command,
)
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.dispatcher import (
    SqlCommandContext,
    SqlCommandDispatcher,
    SqlSessionRequired,
)
from mdtpdb.sql.rewrite import PermissionChecker, RewriteError, temp_table_ddl
from mdtpdb.sql.text import quote_string_literal, strip_leading_comments
from mdtpdb.system_views.registry import SYSTEM_VIEWS


@dataclass
class _Prepared:
    session_id: str
    sql: str
    is_update: bool
    parameters: list[list] | None = None


def _like_pattern(value: str, pattern: str) -> bool:
    """SQL LIKE semantics for the two wildcard characters in Flight SQL."""

    expression = []
    for char in pattern:
        if char == "%":
            expression.append(".*")
        elif char == "_":
            expression.append(".")
        else:
            expression.append(re.escape(char))
    return re.fullmatch("".join(expression), value) is not None


def _quote_identifier(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _optional_string(message, field: str) -> str | None:
    if field in message.DESCRIPTOR.fields_by_name and message.HasField(field):
        return str(getattr(message, field))
    return None


def _is_query_sql(sql: str) -> bool:
    text = strip_leading_comments(sql).strip().rstrip(";").strip()
    if not text:
        return True
    try:
        statement = sqlglot.parse_one(text, read=MdtpDuckDB)
    except Exception:
        first = text.split(None, 1)[0].lower()
        return first in {
            "select",
            "with",
            "values",
            "show",
            "describe",
            "desc",
            "explain",
            "pragma",
        }
    query_types = tuple(
        kind
        for kind in (
            getattr(exp, "Select", None),
            getattr(exp, "Union", None),
            getattr(exp, "Show", None),
            getattr(exp, "Describe", None),
            getattr(exp, "Explain", None),
            getattr(exp, "Pragma", None),
        )
        if kind is not None
    )
    return isinstance(statement, query_types)


def _parameter_literal(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "CAST('nan' AS DOUBLE)"
        if math.isinf(value):
            return "CAST('inf' AS DOUBLE)" if value > 0 else "CAST('-inf' AS DOUBLE)"
        return repr(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime.datetime):
        literal = quote_string_literal(value.isoformat())
        type_name = "TIMESTAMPTZ" if value.tzinfo is not None else "TIMESTAMP"
        return f"{type_name} {literal}"
    if isinstance(value, datetime.date):
        return f"DATE {quote_string_literal(value.isoformat())}"
    if isinstance(value, datetime.time):
        return f"TIME {quote_string_literal(value.isoformat())}"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"FROM_HEX({quote_string_literal(bytes(value).hex())})"
    if isinstance(value, str):
        return quote_string_literal(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(
            _parameter_literal(item) for item in value
        ) + "]"
    raise FlightSqlProtocolError(
        f"unsupported prepared-statement parameter type: {type(value).__name__}"
    )


def _bind_parameters(sql: str, values: list) -> str:
    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except Exception as exc:
        raise FlightSqlProtocolError(str(exc)) from exc
    placeholders = list(expression.find_all(exp.Placeholder))
    if not placeholders:
        if values:
            raise FlightSqlProtocolError(
                "prepared statement has no bind placeholders"
            )
        return sql
    positional = 0
    used = set()
    for placeholder in placeholders:
        token = placeholder.this
        if token is None:
            index = positional
            positional += 1
        else:
            try:
                index = int(str(token)) - 1
            except (TypeError, ValueError) as exc:
                raise FlightSqlProtocolError(
                    f"unsupported parameter placeholder: {token!r}"
                ) from exc
        if index < 0 or index >= len(values):
            raise FlightSqlProtocolError(
                f"prepared statement needs parameter {index + 1}, "
                f"got {len(values)}"
            )
        literal = _parameter_literal(values[index])
        try:
            replacement = sqlglot.parse_one(
                literal,
                read=MdtpDuckDB,
            )
        except Exception as exc:
            raise FlightSqlProtocolError(
                f"cannot render parameter {index + 1}: {exc}"
            ) from exc
        placeholder.replace(replacement)
        used.add(index)
    if len(used) != len(values):
        raise FlightSqlProtocolError(
            f"prepared statement uses {len(used)} parameters, "
            f"got {len(values)}"
        )
    return expression.sql(dialect=MdtpDuckDB)


class FlightSqlService:
    """Implement Flight SQL's catalog metadata and prepared statements."""

    def __init__(self, server) -> None:
        self.server = server
        self._lock = threading.Lock()
        self._prepared: dict[bytes, _Prepared] = {}
        self._system_view_schema_cache: dict[str, bytes] = {}
        self._commands = SqlCommandDispatcher(server)

    # -- metadata ---------------------------------------------------------

    def metadata(self, command: bytes, worker) -> pa.Table:
        parsed = unpack_command(command)
        if parsed is None:
            raise FlightSqlProtocolError("not a Flight SQL command")
        name, message = parsed
        if name == "CommandGetCatalogs":
            return self._get_catalogs()
        if name == "CommandGetDbSchemas":
            return self._get_db_schemas(message, worker)
        if name == "CommandGetTables":
            return self._get_tables(message, worker)
        if name == "CommandGetTableTypes":
            return self._get_table_types()
        if name == "CommandGetSqlInfo":
            return self._get_sql_info(message)
        if name == "CommandGetPrimaryKeys":
            return self._empty_primary_keys()
        if name in {
            "CommandGetExportedKeys",
            "CommandGetImportedKeys",
            "CommandGetCrossReference",
        }:
            return self._empty_foreign_keys()
        if name == "CommandGetXdbcTypeInfo":
            return self._empty_xdbc_types()
        raise FlightSqlProtocolError(
            f"unsupported Flight SQL metadata command: {name}"
        )

    def _metadata_snapshot(self) -> Metadata:
        lock = getattr(self.server, "_lock", None)
        with lock if lock is not None else contextlib.nullcontext():
            return self.server.metadata

    def _get_catalogs(self) -> pa.Table:
        metadata = self._metadata_snapshot()
        names = sorted(metadata.databases)
        schema = pa.schema(
            [
                pa.field("catalog_name", pa.string(), nullable=False),
            ]
        )
        return pa.Table.from_arrays(
            [pa.array(names, type=pa.string())],
            schema=schema,
        )

    def _get_db_schemas(self, command, worker) -> pa.Table:
        metadata = self._metadata_snapshot()
        catalog = _optional_string(command, "catalog")
        pattern = _optional_string(command, "db_schema_filter_pattern")
        catalogs = []
        schemas = []
        for db in sorted(metadata.databases.values(), key=lambda item: item.name):
            if catalog is not None:
                if catalog == "" or db.name != catalog:
                    continue
            for schema in sorted(
                db.schemas.values(), key=lambda item: item.name
            ):
                if pattern is not None and not _like_pattern(schema.name, pattern):
                    continue
                catalogs.append(db.name)
                schemas.append(schema.name)
            if (
                pattern is None or _like_pattern("mdp", pattern)
            ) and "mdp" not in {
                schema_name.lower() for schema_name in db.schemas
            }:
                catalogs.append(db.name)
                schemas.append("mdp")
        schema = pa.schema(
            [
                pa.field("catalog_name", pa.string()),
                pa.field(
                    "db_schema_name",
                    pa.string(),
                    nullable=False,
                ),
            ]
        )
        return pa.Table.from_arrays(
            [
                pa.array(catalogs, type=pa.string()),
                pa.array(schemas, type=pa.string()),
            ],
            schema=schema,
        )

    def _get_tables(self, command, worker) -> pa.Table:
        metadata = self._metadata_snapshot()
        checker = PermissionChecker(metadata, worker.session.user)
        catalog_filter = _optional_string(command, "catalog")
        schema_pattern = _optional_string(command, "db_schema_filter_pattern")
        table_pattern = _optional_string(command, "table_name_filter_pattern")
        wanted_types = {
            str(value).upper() for value in command.table_types
        }
        include_schema = bool(command.include_schema)

        rows = []
        for db in sorted(metadata.databases.values(), key=lambda item: item.name):
            if catalog_filter is not None:
                if catalog_filter == "" or db.name != catalog_filter:
                    continue
            for schema in sorted(
                db.schemas.values(), key=lambda item: item.name
            ):
                if schema_pattern is not None and not _like_pattern(
                    schema.name, schema_pattern
                ):
                    continue
                for table in sorted(
                    schema.tables.values(), key=lambda item: item.name
                ):
                    if wanted_types and "TABLE" not in wanted_types:
                        continue
                    if table_pattern is not None and not _like_pattern(
                        table.name, table_pattern
                    ):
                        continue
                    try:
                        checker.check_select(db, schema, table)
                    except RewriteError:
                        continue
                    rows.append(
                        (db.name, schema.name, table.name, "TABLE", table)
                    )
                for view in sorted(
                    schema.views.values(), key=lambda item: item.name
                ):
                    if wanted_types and "VIEW" not in wanted_types:
                        continue
                    if table_pattern is not None and not _like_pattern(
                        view.name, table_pattern
                    ):
                        continue
                    try:
                        checker.check_select(db, schema, view)
                    except RewriteError:
                        continue
                    rows.append(
                        (db.name, schema.name, view.name, "VIEW", view)
                    )
            if (
                (not wanted_types or "VIEW" in wanted_types)
                and (
                    schema_pattern is None
                    or _like_pattern("mdp", schema_pattern)
                )
                and "mdp"
                not in {name.lower() for name in db.schemas}
            ):
                for view in sorted(SYSTEM_VIEWS, key=lambda item: item.name):
                    if table_pattern is not None and not _like_pattern(
                        view.name, table_pattern
                    ):
                        continue
                    rows.append((db.name, "mdp", view.name, "VIEW", None))

        rows.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
        catalogs = [row[0] for row in rows]
        schemas = [row[1] for row in rows]
        tables = [row[2] for row in rows]
        types = [row[3] for row in rows]
        fields = [
            pa.field("catalog_name", pa.string()),
            pa.field("db_schema_name", pa.string()),
            pa.field("table_name", pa.string(), nullable=False),
            pa.field("table_type", pa.string(), nullable=False),
        ]
        arrays = [
            pa.array(catalogs, type=pa.string()),
            pa.array(schemas, type=pa.string()),
            pa.array(tables, type=pa.string()),
            pa.array(types, type=pa.string()),
        ]
        if include_schema:
            fields.append(
                pa.field("table_schema", pa.binary(), nullable=False)
            )
            arrays.append(
                pa.array(
                    [
                        (
                            self._table_schema_bytes(item[4])
                            if item[4] is not None
                            else self._system_view_schema_bytes(
                                item[2],
                                worker,
                            )
                        )
                        for item in rows
                    ],
                    type=pa.binary(),
                )
            )
        return pa.Table.from_arrays(
            arrays,
            schema=pa.schema(fields),
        )

    def _get_table_types(self) -> pa.Table:
        schema = pa.schema(
            [
                pa.field("table_type", pa.string(), nullable=False),
            ]
        )
        return pa.Table.from_arrays(
            [
                pa.array(
                    ["TABLE", "VIEW"], type=pa.string()
                )
            ],
            schema=schema,
        )

    def _table_schema_bytes(self, table) -> bytes:
        columns = []
        seen = set()
        for column in sorted(
            getattr(table, "columns", []) or [],
            key=lambda item: getattr(item, "ordinal", 0),
        ):
            if column.name in seen:
                continue
            seen.add(column.name)
            columns.append(column)
        if not columns:
            return b""
        try:
            connection = duckdb.connect(":memory:")
            try:
                expressions = ", ".join(
                    f"CAST(NULL AS {column.data_type}) "
                    f"AS {_quote_identifier(column.name)}"
                    for column in columns
                )
                schema = connection.sql(
                    f"SELECT {expressions} LIMIT 0"
                ).to_arrow_table().schema
            finally:
                connection.close()
            return schema.serialize().to_pybytes()
        except Exception:
            # Flight SQL allows the schema to be optional.  Returning an
            # empty value is better than failing metadata discovery because
            # one legacy/extension type cannot be represented.
            return b""

    def _system_view_schema_bytes(self, name: str, worker) -> bytes:
        cached = self._system_view_schema_cache.get(name)
        if cached is not None:
            return cached
        try:
            table = self.server.system_query(
                f"SELECT * FROM mdp.{name} LIMIT 0",
                worker.session.user,
            )
            data = table.schema.serialize().to_pybytes()
        except Exception:
            return b""
        self._system_view_schema_cache[name] = data
        return data

    @staticmethod
    def _empty_table(fields) -> pa.Table:
        schema = pa.schema(fields)
        return pa.Table.from_arrays(
            [pa.array([], type=field.type) for field in fields],
            schema=schema,
        )

    def _empty_primary_keys(self) -> pa.Table:
        return self._empty_table(
            [
                pa.field("catalog_name", pa.string()),
                pa.field("db_schema_name", pa.string()),
                pa.field("table_name", pa.string(), nullable=False),
                pa.field("column_name", pa.string(), nullable=False),
                pa.field("key_name", pa.string()),
                pa.field("key_sequence", pa.int32(), nullable=False),
            ]
        )

    def _empty_foreign_keys(self) -> pa.Table:
        return self._empty_table(
            [
                pa.field("pk_catalog_name", pa.string()),
                pa.field("pk_db_schema_name", pa.string()),
                pa.field("pk_table_name", pa.string(), nullable=False),
                pa.field("pk_column_name", pa.string(), nullable=False),
                pa.field("fk_catalog_name", pa.string()),
                pa.field("fk_db_schema_name", pa.string()),
                pa.field("fk_table_name", pa.string(), nullable=False),
                pa.field("fk_column_name", pa.string(), nullable=False),
                pa.field("key_sequence", pa.int32(), nullable=False),
                pa.field("fk_key_name", pa.string()),
                pa.field("pk_key_name", pa.string()),
                pa.field("update_rule", pa.uint8(), nullable=False),
                pa.field("delete_rule", pa.uint8(), nullable=False),
            ]
        )

    def _empty_xdbc_types(self) -> pa.Table:
        return self._empty_table(
            [
                pa.field("type_name", pa.string(), nullable=False),
                pa.field("data_type", pa.int32(), nullable=False),
                pa.field("column_size", pa.int32()),
                pa.field("literal_prefix", pa.string()),
                pa.field("literal_suffix", pa.string()),
                pa.field("create_params", pa.list_(pa.string())),
                pa.field("nullable", pa.int32(), nullable=False),
                pa.field("case_sensitive", pa.bool_(), nullable=False),
                pa.field("searchable", pa.int32(), nullable=False),
                pa.field("unsigned_attribute", pa.bool_()),
                pa.field("fixed_prec_scale", pa.bool_(), nullable=False),
                pa.field("auto_increment", pa.bool_()),
                pa.field("local_type_name", pa.string()),
                pa.field("minimum_scale", pa.int32()),
                pa.field("maximum_scale", pa.int32()),
                pa.field("sql_data_type", pa.int32(), nullable=False),
                pa.field("datetime_subcode", pa.int32()),
                pa.field("num_prec_radix", pa.int32()),
                pa.field("interval_precision", pa.int32()),
            ]
        )

    def _get_sql_info(self, command) -> pa.Table:
        rows = self._sql_info_rows()
        requested = set(int(value) for value in command.info)
        if requested:
            rows = [row for row in rows if row[0] in requested]
        return _sql_info_table(rows)

    def _sql_info_rows(self) -> list[tuple[int, str, object]]:
        return [
            (fs.SqlInfo.FLIGHT_SQL_SERVER_NAME, "string", "MDTPDB"),
            (fs.SqlInfo.FLIGHT_SQL_SERVER_VERSION, "string", __version__),
            (fs.SqlInfo.FLIGHT_SQL_SERVER_ARROW_VERSION, "string", pa.__version__),
            (fs.SqlInfo.FLIGHT_SQL_SERVER_READ_ONLY, "bool", False),
            (fs.SqlInfo.FLIGHT_SQL_SERVER_SQL, "bool", True),
            (fs.SqlInfo.FLIGHT_SQL_SERVER_SUBSTRAIT, "bool", False),
            (fs.SqlInfo.FLIGHT_SQL_SERVER_TRANSACTION, "int32", 0),
            (fs.SqlInfo.FLIGHT_SQL_SERVER_CANCEL, "bool", True),
            (fs.SqlInfo.FLIGHT_SQL_SERVER_BULK_INGESTION, "bool", True),
            (fs.SqlInfo.FLIGHT_SQL_SERVER_INGEST_TRANSACTIONS_SUPPORTED, "bool", False),
            (fs.SqlInfo.FLIGHT_SQL_SERVER_STATEMENT_TIMEOUT, "int32", 0),
            (fs.SqlInfo.FLIGHT_SQL_SERVER_TRANSACTION_TIMEOUT, "int32", 0),
            (fs.SqlInfo.SQL_DDL_CATALOG, "bool", True),
            (fs.SqlInfo.SQL_DDL_SCHEMA, "bool", True),
            (fs.SqlInfo.SQL_DDL_TABLE, "bool", True),
            (fs.SqlInfo.SQL_IDENTIFIER_QUOTE_CHAR, "string", '"'),
            (fs.SqlInfo.SQL_SCHEMA_TERM, "string", "schema"),
            (fs.SqlInfo.SQL_PROCEDURE_TERM, "string", "procedure"),
            (fs.SqlInfo.SQL_CATALOG_TERM, "string", "database"),
            (fs.SqlInfo.SQL_CATALOG_AT_START, "bool", True),
        ]

    # -- prepared statements ---------------------------------------------

    def action(self, action_type: str, body: bytes, worker) -> bytes:
        session_id = worker.session.session_id
        if action_type == PREPARED_CREATE:
            request = unpack_any(
                body, fs.ActionCreatePreparedStatementRequest
            )
            if getattr(request, "transaction_id", b""):
                raise FlightSqlProtocolError(
                    "transactions are not supported"
                )
            sql = str(request.query or "").strip()
            if not sql:
                raise FlightSqlProtocolError(
                    "CreatePreparedStatement requires non-empty SQL"
                )
            handle = uuid.uuid4().hex.encode("ascii")
            record = _Prepared(
                session_id=session_id,
                sql=sql,
                is_update=not _is_query_sql(sql),
            )
            with self._lock:
                self._prepared[handle] = record
            try:
                parameter_schema = parameter_schema_bytes(
                    sql,
                    self._metadata_snapshot(),
                    worker.session.current_db,
                    getattr(worker.session, "current_schema", "public"),
                )
            except Exception:
                log.exception("flight sql: parameter schema inference failed")
                parameter_schema = b""
            result = fs.ActionCreatePreparedStatementResult(
                prepared_statement_handle=handle,
                parameter_schema=parameter_schema,
                is_update=record.is_update,
            )
            return pack_any(result)

        if action_type == PREPARED_CLOSE:
            request = unpack_any(
                body, fs.ActionClosePreparedStatementRequest
            )
            handle = bytes(request.prepared_statement_handle or b"")
            with self._lock:
                record = self._prepared.get(handle)
                if record is not None and record.session_id == session_id:
                    self._prepared.pop(handle, None)
            return b""

        if action_type == SET_SESSION_OPTIONS:
            request = unpack_any(body, fp.SetSessionOptionsRequest)
            return self._set_session_options(request, worker)
        if action_type == GET_SESSION_OPTIONS:
            request = unpack_any(body, fp.GetSessionOptionsRequest)
            return self._get_session_options(worker).SerializeToString()
        if action_type == CLOSE_SESSION:
            request = unpack_any(body, fp.CloseSessionRequest)
            self.server.session_manager.remove(session_id)
            try:
                worker.close()
            except Exception:
                log.exception("flight: session close failed")
            return fp.CloseSessionResult(
                status=fp.CloseSessionResult.Status.CLOSED
            ).SerializeToString()

        raise FlightSqlProtocolError(
            f"unsupported Flight SQL action: {action_type}"
        )

    def _session_option_string(self, value) -> str | None:
        kind = value.WhichOneof("option_value")
        if kind == "string_value":
            return str(value.string_value)
        return None

    def _set_session_options(self, request, worker) -> bytes:
        catalog = None
        schema = None
        errors = {}
        for name, value in request.session_options.items():
            lowered = str(name).lower()
            if lowered in {
                "catalog",
                "database",
                "adbc.connection.catalog",
            }:
                text = self._session_option_string(value)
                if text is None:
                    errors[name] = fp.SetSessionOptionsResult.Error(
                        value=fp.SetSessionOptionsResult.INVALID_VALUE
                    )
                else:
                    catalog = text
            elif lowered in {
                "schema",
                "db_schema",
                "adbc.connection.db_schema",
            }:
                text = self._session_option_string(value)
                if text is None:
                    errors[name] = fp.SetSessionOptionsResult.Error(
                        value=fp.SetSessionOptionsResult.INVALID_VALUE
                    )
                else:
                    schema = text
        if errors:
            return fp.SetSessionOptionsResult(
                errors=errors
            ).SerializeToString()
        try:
            worker.reconfigure(database=catalog, schema=schema)
        except Exception as exc:
            for name in request.session_options:
                errors[name] = fp.SetSessionOptionsResult.Error(
                    value=fp.SetSessionOptionsResult.ERROR
                )
            return fp.SetSessionOptionsResult(
                errors=errors
            ).SerializeToString()
        return fp.SetSessionOptionsResult().SerializeToString()

    def _get_session_options(self, worker) -> object:
        result = fp.GetSessionOptionsResult()
        if worker.session.current_db is not None:
            result.session_options["catalog"].string_value = str(
                worker.session.current_db
            )
        result.session_options["schema"].string_value = str(
            worker.session.current_schema
        )
        return result

    def prepared_sqls(self, handle: bytes, worker) -> list[str]:
        with self._lock:
            record = self._prepared.get(bytes(handle))
        if record is None or record.session_id != worker.session.session_id:
            raise FlightSqlProtocolError("prepared statement not found")
        if record.parameters is None:
            return [record.sql]
        return [
            _bind_parameters(record.sql, list(values))
            for values in record.parameters
        ]

    def prepared_sql(self, handle: bytes, worker) -> str:
        statements = self.prepared_sqls(handle, worker)
        if len(statements) != 1:
            raise FlightSqlProtocolError(
                "multiple parameter sets are only supported for updates"
            )
        return statements[0]

    def bind_prepared(self, handle: bytes, table, worker) -> None:
        """Bind Arrow parameter rows to a Flight SQL prepared statement."""

        with self._lock:
            record = self._prepared.get(bytes(handle))
        if record is None or record.session_id != worker.session.session_id:
            raise FlightSqlProtocolError("prepared statement not found")
        if table.num_rows == 0:
            with self._lock:
                current = self._prepared.get(bytes(handle))
                if current is not None:
                    current.parameters = None
            return
        rows = [
            [column[index].as_py() for column in table.columns]
            for index in range(table.num_rows)
        ]
        for values in rows:
            _bind_parameters(record.sql, values)
        with self._lock:
            current = self._prepared.get(bytes(handle))
            if current is None or current.session_id != worker.session.session_id:
                raise FlightSqlProtocolError("prepared statement not found")
            current.parameters = rows

    def prepared_is_update(self, handle: bytes, worker) -> bool:
        with self._lock:
            record = self._prepared.get(bytes(handle))
        if record is None or record.session_id != worker.session.session_id:
            raise FlightSqlProtocolError("prepared statement not found")
        return record.is_update

    # -- statement updates ------------------------------------------------

    def statement_update(self, sql: str, worker) -> int:
        """Execute one Flight SQL update through the shared dispatcher."""

        text = strip_leading_comments(sql).strip()
        temp_effect = temp_table_ddl(text)
        first = text.lstrip().split(None, 1)[0].lower() if text else ""
        temp_tables = (
            worker.session_temp_tables()
            if temp_effect is not None
            or first in ("insert", "update", "delete")
            else set()
        )
        context = SqlCommandContext(
            user=worker.session.user,
            database=worker.session.current_db,
            session_id=worker.session.session_id,
            temp_tables=temp_tables,
        )
        try:
            if temp_effect is not None:
                kind, name = temp_effect
                if kind == "create" or name in temp_tables:
                    return self._execute_session_update(
                        sql,
                        worker,
                        ddl=True,
                    )
            try:
                return self._commands.execute_update(sql, context)
            except SqlSessionRequired:
                if not temp_tables:
                    raise
                return self._execute_session_update(
                    sql,
                    worker,
                    ddl=False,
                )
        except (FlightSqlProtocolError, RewriteError):
            raise
        except Exception as exc:
            raise FlightSqlProtocolError(str(exc)) from exc

    def _execute_session_update(
        self,
        sql: str,
        worker,
        *,
        ddl: bool,
    ) -> int:
        """Run a temp-table DDL/DML in the session worker."""
        self.server.assign_session_resources(worker)
        worker.exec_sql(sql)
        _, generator = worker.get_schema_and_generator_raw()
        rows = 0
        for batch in generator:
            if ddl:
                continue
            if (
                batch.num_columns == 1
                and batch.schema.names[0].lower()
                in ("count", "rows_affected")
            ):
                for value in batch.column(0).to_pylist():
                    if isinstance(value, int):
                        rows += value
            else:
                rows += batch.num_rows
        return 0 if ddl else rows


def _sql_info_table(rows: list[tuple[int, str, object]]) -> pa.Table:
    kinds = {
        "string": 0,
        "bool": 1,
        "bigint": 2,
        "int32": 3,
        "string_list": 4,
        "int32_to_int32_list_map": 5,
    }
    fields = [
        pa.field("string_value", pa.string()),
        pa.field("bool_value", pa.bool_()),
        pa.field("bigint_value", pa.int64()),
        pa.field("int32_bitmask", pa.int32()),
        pa.field("string_list", pa.list_(pa.string())),
        pa.field("int32_to_int32_list_map", pa.map_(pa.int32(), pa.list_(pa.int32()))),
    ]
    values: dict[str, list] = {
        "string": [],
        "bool": [],
        "bigint": [],
        "int32": [],
        "string_list": [],
        "int32_to_int32_list_map": [],
    }
    types = []
    offsets = []
    info_names = []
    for info_name, kind, value in rows:
        if kind not in values:
            raise ValueError(f"unsupported SqlInfo value kind: {kind}")
        info_names.append(int(info_name))
        type_code = kinds[kind]
        types.append(type_code)
        offsets.append(len(values[kind]))
        values[kind].append(value)

    children = [
        pa.array(values["string"], type=pa.string()),
        pa.array(values["bool"], type=pa.bool_()),
        pa.array(values["bigint"], type=pa.int64()),
        pa.array(values["int32"], type=pa.int32()),
        pa.array(values["string_list"], type=pa.list_(pa.string())),
        pa.array(
            values["int32_to_int32_list_map"],
            type=pa.map_(pa.int32(), pa.list_(pa.int32())),
        ),
    ]
    union = pa.UnionArray.from_dense(
        pa.array(types, type=pa.int8()),
        pa.array(offsets, type=pa.int32()),
        children,
        field_names=[field.name for field in fields],
        type_codes=[0, 1, 2, 3, 4, 5],
    )
    schema = pa.schema(
        [
            pa.field("info_name", pa.uint32(), nullable=False),
            pa.field("value", union.type, nullable=False),
        ]
    )
    return pa.Table.from_arrays(
        [pa.array(info_names, type=pa.uint32()), union],
        schema=schema,
    )
