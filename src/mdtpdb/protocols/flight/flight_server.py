# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

import base64
import json
import threading
import uuid
from multiprocessing import shared_memory
from pathlib import Path

import pyarrow as pa
from pyarrow import flight

from mdtpdb.protocols.flight_sql import Flight_pb2 as flight_pb
from mdtpdb.protocols.flight_sql import FlightSql_pb2 as flight_sql
from mdtpdb.protocols.mdtp_flight import MdtpFlight_pb2 as mdtp_api
from mdtpdb.protocols.mdtp_flight.protocol import (
    COMMAND_ACTION,
    IMPORT_COMMANDS,
    READ_COMMANDS,
    MdtpFlightProtocolError,
    pack_message,
    unpack_command as unpack_mdtp_command,
)
from mdtpdb.protocols.flight_sql.protocol import (
    CLOSE_SESSION,
    FLIGHT_SESSION_ACTIONS,
    FLIGHT_SQL_ACTIONS,
    FLIGHT_SQL_METADATA_COMMANDS,
    GET_SESSION_OPTIONS,
    PREPARED_CLOSE,
    PREPARED_CREATE,
    SET_SESSION_OPTIONS,
    FlightSqlProtocolError,
    unpack_any,
    unpack_command,
)
from mdtpdb.runtime.client_address import normalize_client_ip
from mdtpdb.replication.protocol import REPLICATION_ACTION
from mdtpdb.session.slots import read_slot_batch
from mdtpdb.storage.ingestion.ingest_worker import (
    SHM_BATCH_OVERHEAD_BYTES,
    SHM_BATCH_THRESHOLD_BYTES,
    IngestionWorkerClient,
)


class SessionMiddleware(flight.ServerMiddleware):
    def __init__(
        self,
        session_id=None,
        session_token=None,
        *,
        send_bearer: bool = False,
    ):
        self.session_id = session_id
        self.session_token = session_token
        self.send_bearer = send_bearer

    def sending_headers(self):
        if (
            self.send_bearer
            and self.session_id
            and self.session_token
        ):
            return {
                "authorization": (
                    f"Bearer {self.session_id}:{self.session_token}"
                )
            }
        return {}


class SessionMiddlewareFactory(flight.ServerMiddlewareFactory):
    def __init__(self, backend=None):
        self.backend = backend

    def start_call(self, info, headers):
        session_id = None
        session_token = None
        authorization = None
        for key in headers:
            lowered = str(key).lower()
            values = headers[key]
            if lowered == "session-id" and values:
                session_id = values[0]
            elif lowered == "session-token" and values:
                session_token = values[0]
            elif lowered == "authorization" and values:
                authorization = values[0]
        send_bearer = False
        if session_id is None and session_token is None and authorization:
            value = str(authorization).strip()
            if value.lower().startswith("basic ") and self.backend is not None:
                try:
                    decoded = base64.b64decode(
                        value[6:].strip().encode("ascii")
                    ).decode("utf-8")
                    username, password = decoded.split(":", 1)
                    result = self.backend.flight_sql_authenticate(
                        username,
                        password,
                    )
                    session_id = str(result["session_id"])
                    session_token = str(result["session_token"])
                    send_bearer = True
                except Exception as exc:
                    raise flight.FlightUnauthenticatedError(
                        str(exc)
                    ) from exc
            elif value.lower().startswith("bearer "):
                value = value[7:].strip()
                if ":" in value:
                    session_id, session_token = value.split(":", 1)

        return SessionMiddleware(
            session_id,
            session_token,
            send_bearer=send_bearer,
        )


class _MdtpAuthHandler(flight.ServerAuthHandler):
    """Permissive handshake hook for header-based Flight authentication.

    Basic credentials are validated by ``SessionMiddlewareFactory``; the
    session layer enforces authentication on every later call.  A no-op
    handshake keeps both the custom session headers and standard FastAPI-like
    ``authenticate_basic_token`` flows available.
    """

    def authenticate(self, outgoing, incoming):
        return None

    def is_valid(self, token):
        return ""


class MdtpFlightServer(flight.FlightServerBase):
    """Arrow Flight protocol adapter.

    All session, query and ingestion semantics live behind ``backend``. The
    coordinator passes its local FlightSessionService; a Flight gateway process
    passes an RPC backend with the same methods.
    """

    def __init__(self, backend, location, tls_config=None):
        self.backend = backend
        self._results = {}
        self._result_lock = threading.Lock()
        self._auth_handler = _MdtpAuthHandler(backend)
        kwargs = {
            "middleware": {
                "session": SessionMiddlewareFactory(backend)
            },
            "auth_handler": self._auth_handler,
        }
        if tls_config is not None and tls_config.enabled:
            cert = Path(tls_config.cert_file).read_bytes()
            key = Path(tls_config.key_file).read_bytes()
            kwargs["tls_certificates"] = [(cert, key)]
        super().__init__(location, **kwargs)

    @staticmethod
    def _session_context(context):
        mw = context.get_middleware("session")
        session_id = mw.session_id if mw is not None else None
        token = mw.session_token if mw is not None else None
        return session_id, token

    def _call(self, method: str, *args, **kwargs):
        try:
            return getattr(self.backend, method)(*args, **kwargs)
        except flight.FlightServerError:
            raise
        except Exception as exc:
            raise flight.FlightServerError(str(exc)) from exc

    def do_action(self, context, action):
        session_id, token = self._session_context(context)
        body_bytes = action.body.to_pybytes()
        if action.type == "login":
            try:
                payload = (
                    json.loads(body_bytes.decode("utf-8"))
                    if body_bytes
                    else {}
                )
            except Exception:
                payload = None
            if isinstance(payload, dict):
                payload["client_ip"] = normalize_client_ip(
                    context.peer()
                )
                body_bytes = json.dumps(payload).encode("utf-8")
        if action.type == COMMAND_ACTION:
            result = self._call(
                "flight_api_command",
                action.type,
                body_bytes,
                session_id,
                token,
            )
            yield flight.Result(result or b"")
            return
        if action.type == "CancelFlightInfo":
            try:
                request = unpack_any(
                    body_bytes,
                    flight_pb.CancelFlightInfoRequest,
                )
            except FlightSqlProtocolError as exc:
                raise flight.FlightServerError(str(exc)) from exc
            tickets = []
            for endpoint in request.info.endpoints:
                try:
                    tickets.append(endpoint.ticket.ticket.decode("utf-8"))
                except UnicodeDecodeError:
                    continue
            cancelled = False
            with self._result_lock:
                known = [ticket for ticket in tickets if ticket in self._results]
                for ticket in known:
                    self._results.pop(ticket, None)
            if known:
                try:
                    result = self._call(
                        "action",
                        "cancel",
                        json.dumps({"session_id": session_id}),
                        session_id,
                        token,
                    )
                    cancelled = bool(result.get("cancelled"))
                except Exception:
                    cancelled = False
            status = (
                flight_pb.CancelFlightInfoResult.CANCEL_STATUS_CANCELLED
                if cancelled
                else flight_pb.CancelFlightInfoResult.CANCEL_STATUS_NOT_CANCELLABLE
            )
            yield flight.Result(
                flight_pb.CancelFlightInfoResult(
                    status=status
                ).SerializeToString()
            )
            return
        if action.type in FLIGHT_SQL_ACTIONS or action.type in FLIGHT_SESSION_ACTIONS:
            result = self._call(
                "flight_sql_action",
                action.type,
                body_bytes,
                session_id,
                token,
            )
            yield flight.Result(result or b"")
            return
        body = body_bytes.decode("utf-8")
        result = self._call(
            "action",
            action.type,
            body,
            session_id,
            token,
        )
        if result is None:
            yield flight.Result(b"")
            return
        yield flight.Result(json.dumps(result).encode())

    def list_actions(self, context):
        return [
            flight.ActionType(
                "login",
                "Open a session. Body: JSON {user, database, schema}",
            ),
            flight.ActionType("logout", "Close a session. Body: session_id"),
            flight.ActionType("health", "Server status and counters"),
            flight.ActionType(
                "create_user",
                "Create/update a catalog user. Body: JSON {user, password, superuser, update}",
            ),
            flight.ActionType(
                "compact",
                "Run compaction now. Body: JSON {database, schema, table, force}",
            ),
            flight.ActionType(
                "backup_metadata",
                "Copy the catalog to a standalone DuckDB file. Body: JSON {path}",
            ),
            flight.ActionType(
                "cancel",
                "Cancel a running query. Body: JSON {session_id}",
            ),
            flight.ActionType(
                "kill",
                "Terminate a session and its DuckDB child. Body: JSON {session_id}",
            ),
            flight.ActionType(
                PREPARED_CREATE,
                "Create a Flight SQL prepared statement. Body: Any(ActionCreatePreparedStatementRequest)",
            ),
            flight.ActionType(
                PREPARED_CLOSE,
                "Close a Flight SQL prepared statement. Body: Any(ActionClosePreparedStatementRequest)",
            ),
            flight.ActionType(
                SET_SESSION_OPTIONS,
                "Set Flight SQL session options. Body: Any(SetSessionOptionsRequest)",
            ),
            flight.ActionType(
                GET_SESSION_OPTIONS,
                "Get Flight SQL session options. Body: Any(GetSessionOptionsRequest)",
            ),
            flight.ActionType(
                CLOSE_SESSION,
                "Close the Flight SQL session. Body: Any(CloseSessionRequest)",
            ),
            flight.ActionType(
                "CancelFlightInfo",
                "Cancel a running Flight SQL query. Body: CancelFlightInfoRequest",
            ),
            flight.ActionType(
                COMMAND_ACTION,
                "Typed MDTP Flight command. Body: Any(mdtpdb.flight.*Request)",
            ),
            flight.ActionType(
                REPLICATION_ACTION,
                "Catalog replication pull (token-authenticated). Body: JSON {token, op, ...}",
            ),
        ]

    @staticmethod
    def _read_put_table(reader):
        batches = []
        for chunk in reader:
            batch = getattr(chunk, "data", chunk)
            if batch is not None:
                batches.append(batch)
        schema = getattr(reader, "schema", None)
        if batches:
            return pa.Table.from_batches(
                batches,
                schema=schema if schema is not None else None,
            )
        if schema is not None:
            return pa.Table.from_batches([], schema=schema)
        return pa.table({})

    def do_put(self, context, descriptor, reader, writer):
        session_id, token = self._session_context(context)
        peer = context.peer()
        flight_sql_ingest = False
        node_import_ingest = False
        try:
            parsed = unpack_command(descriptor.command)
        except FlightSqlProtocolError as exc:
            raise flight.FlightServerError(str(exc)) from exc
        if parsed is not None:
            name, message = parsed
            if name in {
                "CommandStatementUpdate",
                "CommandPreparedStatementUpdate",
            }:
                if getattr(message, "transaction_id", b""):
                    raise flight.FlightServerError(
                        "transactions are not supported"
                    )
                if name == "CommandStatementUpdate":
                    count = self._call(
                        "flight_sql_update",
                        message.query,
                        session_id,
                        token,
                        peer,
                    )
                else:
                    table = self._read_put_table(reader)
                    if table.num_rows:
                        self._call(
                            "flight_sql_bind_prepared",
                            bytes(message.prepared_statement_handle),
                            table,
                            session_id,
                            token,
                        )
                    count = self._call(
                        "flight_sql_prepared_update",
                        bytes(message.prepared_statement_handle),
                        session_id,
                        token,
                        peer,
                    )
                writer.write(
                    flight_sql.DoPutUpdateResult(
                        record_count=int(count)
                    ).SerializeToString()
                )
                return
            if name == "CommandPreparedStatementQuery":
                if getattr(message, "transaction_id", b""):
                    raise flight.FlightServerError(
                        "transactions are not supported"
                    )
                table = self._read_put_table(reader)
                self._call(
                    "flight_sql_bind_prepared",
                    bytes(message.prepared_statement_handle),
                    table,
                    session_id,
                    token,
                )
                writer.write(
                    flight_sql.DoPutPreparedStatementResult().SerializeToString()
                )
                return
            if name == "CommandStatementIngest":
                if message.transaction_id:
                    raise flight.FlightServerError(
                        "transactions are not supported"
                    )
                if message.temporary:
                    raise flight.FlightServerError(
                        "temporary Flight SQL ingest is not supported"
                    )
                if_not_exist = "create"
                if_exists = "append"
                if message.HasField("table_definition_options"):
                    options = message.table_definition_options
                    if (
                        options.if_not_exist
                        == flight_sql.CommandStatementIngest.TableDefinitionOptions.TABLE_NOT_EXIST_OPTION_UNSPECIFIED
                        or options.if_exists
                        == flight_sql.CommandStatementIngest.TableDefinitionOptions.TABLE_EXISTS_OPTION_UNSPECIFIED
                    ):
                        raise flight.FlightServerError(
                            "Flight SQL ingest requires explicit table definition options"
                        )
                    if (
                        options.if_not_exist
                        == flight_sql.CommandStatementIngest.TableDefinitionOptions.TABLE_NOT_EXIST_OPTION_FAIL
                    ):
                        if_not_exist = "fail"
                    if (
                        options.if_exists
                        == flight_sql.CommandStatementIngest.TableDefinitionOptions.TABLE_EXISTS_OPTION_FAIL
                    ):
                        if_exists = "fail"
                    elif (
                        options.if_exists
                        == flight_sql.CommandStatementIngest.TableDefinitionOptions.TABLE_EXISTS_OPTION_REPLACE
                    ):
                        if_exists = "replace"
                payload = {
                    "table": message.table,
                    "mode": "overwrite" if if_exists == "replace" else "append",
                    "database": (
                        message.catalog
                        if message.HasField("catalog") and message.catalog
                        else None
                    ),
                    "schema": (
                        message.schema
                        if message.HasField("schema") and message.schema
                        else None
                    ),
                    "if_not_exist": if_not_exist,
                    "if_exists": if_exists,
                }
                flight_sql_ingest = True
            else:
                raise flight.FlightServerError(
                    f"unsupported Flight SQL DoPut command: {name}"
                )
        else:
            node_import = None
            try:
                node_import = unpack_mdtp_command(
                    descriptor.command,
                    allowed=IMPORT_COMMANDS,
                    description="node import command",
                )
            except MdtpFlightProtocolError as exc:
                raise flight.FlightServerError(str(exc)) from exc
            if node_import is not None:
                name, message = node_import
                if name != "NodeImportTableFileRequest":
                    raise flight.FlightServerError(
                        f"unsupported node DoPut command: {name}"
                    )
                payload = {
                    "database": message.database or None,
                    "schema": message.schema or None,
                    "table": message.table,
                    "mode": message.mode or "append",
                    "request_id": message.request_id or None,
                }
                node_import_ingest = True
            else:
                try:
                    payload = json.loads(descriptor.command.decode() or "{}")
                except (TypeError, ValueError) as exc:
                    raise flight.FlightServerError(
                        f"do_put: command must be JSON: {exc}"
                    ) from exc
                if not isinstance(payload, dict):
                    raise flight.FlightServerError(
                        "do_put: command must be a JSON object"
                    )

        def write_result(result):
            if flight_sql_ingest:
                writer.write(
                    flight_sql.DoPutUpdateResult(
                        record_count=int(result.get("rows") or 0)
                    ).SerializeToString()
                )
            elif node_import_ingest:
                detail = mdtp_api.NodeImportTableFileResult(
                    database=str(result.get("database") or ""),
                    schema=str(result.get("schema") or ""),
                    table=str(result.get("table") or ""),
                    file=str(result.get("file") or ""),
                    rows=int(result.get("rows") or 0),
                    bytes=int(result.get("bytes") or 0),
                )
                message = mdtp_api.CommandResult(
                    message="table file imported",
                    affected=int(result.get("rows") or 0),
                )
                message.detail.Pack(detail)
                writer.write(pack_message(message))
            else:
                writer.write(json.dumps(result).encode())

        iterator = iter(reader)
        first_batch = None
        for chunk in iterator:
            batch = getattr(chunk, "data", chunk)
            if batch is not None:
                first_batch = batch
                break
        if first_batch is None:
            result = self._call(
                "ingest_empty",
                payload,
                session_id,
                token,
                getattr(reader, "schema", None),
            )
            write_result(result)
            return

        info = self._call(
            "ingest_begin",
            payload,
            session_id,
            token,
            first_batch.schema,
        )
        if info.get("already_applied"):
            write_result(info["result"])
            return
        client = None
        try:
            client = IngestionWorkerClient(info["worker_endpoint"])
            shm_bytes = 0
            if int(first_batch.nbytes) >= SHM_BATCH_THRESHOLD_BYTES:
                shm_bytes = (
                    int(first_batch.nbytes) + SHM_BATCH_OVERHEAD_BYTES
                )
            if info["mode"] == "partitioned":
                client.begin_partitioned(
                    metadata=info["metadata"],
                    database=info["database"],
                    schema=info["schema"],
                    table=info["table"],
                    staging_dir=info["staging_dir"],
                    operation_id=info["operation_id"],
                    json_columns=info.get("json_columns") or [],
                    list_types=info.get("list_types") or {},
                    column_types=info.get("column_types") or [],
                    shm_bytes=shm_bytes,
                )
            else:
                client.begin_file(
                    info["file_path"],
                    json_columns=info.get("json_columns") or [],
                    list_types=info.get("list_types") or {},
                    column_types=info.get("column_types") or [],
                    shm_bytes=shm_bytes,
                )
            client.send_batch(first_batch)
            for chunk in iterator:
                batch = getattr(chunk, "data", chunk)
                if batch is None:
                    continue
                client.send_batch(batch)
            worker_result = client.finish()
            result = self._call(
                "ingest_finish",
                info["stream_id"],
                worker_result,
            )
        except Exception:
            if client is not None:
                try:
                    client.abort()
                except Exception:
                    pass
            try:
                self._call(
                    "ingest_abort",
                    info["stream_id"],
                    True,
                )
            except Exception:
                pass
            raise
        finally:
            if client is not None:
                client.close()

        write_result(result)

    def get_flight_info(self, context, descriptor):
        session_id, token = self._session_context(context)
        peer = context.peer()
        try:
            parsed = unpack_command(descriptor.command)
        except FlightSqlProtocolError as exc:
            raise flight.FlightServerError(str(exc)) from exc
        if parsed is not None:
            name, message = parsed
            if name == "CommandStatementQuery":
                if getattr(message, "transaction_id", b""):
                    raise flight.FlightServerError(
                        "transactions are not supported"
                    )
                result = self._call(
                    "query_start",
                    session_id,
                    token,
                    message.query,
                    peer,
                )
                return self._query_flight_info(descriptor, result)
            if name == "CommandPreparedStatementQuery":
                result = self._call(
                    "flight_sql_prepared_query_start",
                    bytes(message.prepared_statement_handle),
                    session_id,
                    token,
                    peer,
                )
                return self._query_flight_info(descriptor, result)
            if name in FLIGHT_SQL_METADATA_COMMANDS:
                table = self._call(
                    "flight_sql_metadata",
                    descriptor.command,
                    session_id,
                    token,
                )
                ticket = "fsmeta:" + uuid.uuid4().hex
                with self._result_lock:
                    self._results[ticket] = {"table": table}
                return flight.FlightInfo(
                    table.schema,
                    descriptor,
                    [
                        flight.FlightEndpoint(
                            flight.Ticket(ticket.encode()),
                            [],
                        )
                    ],
                    -1,
                    -1,
                )
            raise flight.FlightServerError(
                f"unsupported Flight SQL command: {name}"
            )

        try:
            custom = unpack_mdtp_command(
                descriptor.command,
                allowed=READ_COMMANDS,
                description="read command",
            )
        except MdtpFlightProtocolError as exc:
            raise flight.FlightServerError(str(exc)) from exc
        if custom is not None:
            table = self._call(
                "flight_api_query",
                descriptor.command,
                session_id,
                token,
            )
            ticket = "mdtpmeta:" + uuid.uuid4().hex
            with self._result_lock:
                self._results[ticket] = {"table": table}
            return flight.FlightInfo(
                table.schema,
                descriptor,
                [
                    flight.FlightEndpoint(
                        flight.Ticket(ticket.encode()),
                        [],
                    )
                ],
                -1,
                -1,
            )

        sql = descriptor.command.decode()
        result = self._call(
            "query_start",
            session_id,
            token,
            sql,
            peer,
        )
        return self._query_flight_info(descriptor, result)

    def _query_flight_info(self, descriptor, result):
        schema = result["schema"]
        ticket = result["ticket"]
        with self._result_lock:
            self._results[ticket] = {
                "schema": schema,
                "first_slot": result.get("first_slot"),
                "empty": bool(result.get("empty")),
            }
            if result.get("table") is not None:
                self._results[ticket]["table"] = result["table"]
        return flight.FlightInfo(
            schema,
            descriptor,
            [
                flight.FlightEndpoint(
                    flight.Ticket(ticket.encode()),
                    []
                )
            ],
            -1,
            -1,
        )

    def get_schema(self, context, descriptor):
        session_id, token = self._session_context(context)
        peer = context.peer()
        try:
            parsed = unpack_command(descriptor.command)
        except FlightSqlProtocolError as exc:
            raise flight.FlightServerError(str(exc)) from exc
        if parsed is None:
            try:
                custom = unpack_mdtp_command(
                    descriptor.command,
                    allowed=READ_COMMANDS,
                    description="read command",
                )
            except MdtpFlightProtocolError as exc:
                raise flight.FlightServerError(str(exc)) from exc
            if custom is not None:
                table = self._call(
                    "flight_api_query",
                    descriptor.command,
                    session_id,
                    token,
                )
                return flight.SchemaResult(table.schema)
            raise flight.FlightServerError(
                "GetSchema is only supported for typed MDTP or Flight SQL commands"
            )
        name, message = parsed
        if name == "CommandStatementQuery":
            schema = self._call(
                "flight_sql_query_schema",
                message.query,
                session_id,
                token,
                peer,
            )
            return flight.SchemaResult(schema)
        if name == "CommandPreparedStatementQuery":
            schema = self._call(
                "flight_sql_prepared_query_schema",
                bytes(message.prepared_statement_handle),
                session_id,
                token,
                peer,
            )
            return flight.SchemaResult(schema)
        if name in {
            "CommandGetCatalogs",
            "CommandGetDbSchemas",
            "CommandGetTables",
            "CommandGetTableTypes",
            "CommandGetSqlInfo",
        }:
            table = self._call(
                "flight_sql_metadata",
                descriptor.command,
                session_id,
                token,
            )
            return flight.SchemaResult(table.schema)
        raise flight.FlightServerError(
            f"GetSchema is not supported for Flight SQL command: {name}"
        )

    def do_get(self, context, ticket):
        session_id, token = self._session_context(context)
        key = ticket.ticket.decode()
        with self._result_lock:
            result = self._results.pop(key, None)
        if result is None:
            raise flight.FlightServerError("result ticket not found")
        if "table" in result:
            table = result["table"]
            return flight.GeneratorStream(
                table.schema,
                iter(table.to_batches()),
            )
        schema = result["schema"]
        if result["empty"]:
            return flight.GeneratorStream(schema, iter(()))

        first_slot = result["first_slot"]
        if first_slot is None:
            raise flight.FlightServerError("result ticket has no first batch")

        def generator():
            shm = shared_memory.SharedMemory(name=session_id)
            batch = None
            pending_slot = None
            completed = False
            try:
                pending_slot = first_slot
                batch = read_slot_batch(shm.buf, pending_slot)
                yield batch
                self._call(
                    "query_release",
                    session_id,
                    token,
                    key,
                    pending_slot,
                )
                pending_slot = None
                batch = None
                while True:
                    result = self._call(
                        "query_next",
                        session_id,
                        token,
                        key,
                    )
                    slot = result.get("slot")
                    if slot is None:
                        completed = True
                        break
                    pending_slot = slot
                    batch = read_slot_batch(shm.buf, pending_slot)
                    yield batch
                    self._call(
                        "query_release",
                        session_id,
                        token,
                        key,
                        pending_slot,
                    )
                    pending_slot = None
                    batch = None
            finally:
                if pending_slot is not None:
                    try:
                        self._call(
                            "query_release",
                            session_id,
                            token,
                            key,
                            pending_slot,
                        )
                    except Exception:
                        pass
                if not completed:
                    try:
                        self._call(
                            "query_close",
                            session_id,
                            token,
                            key,
                        )
                    except Exception:
                        pass
                batch = None
                try:
                    shm.close()
                except Exception:
                    pass

        return flight.GeneratorStream(schema, generator())
