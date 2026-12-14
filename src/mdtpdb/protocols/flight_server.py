import hmac
import json
import secrets
import time
from pathlib import Path

import pyarrow as pa
from pyarrow import flight

from mdtpdb.catalog.metadata import DEFAULT_SCHEMA
from mdtpdb.catalog.commands import parse_create_table_as
from mdtpdb.core.sessions_view import is_system_query
from mdtpdb.core.session.sql_session import SQLSession
from mdtpdb.core.password_policy import before_password_change_allowed
from mdtpdb.core.session.sql_session_worker import SQLSessionWorker
from mdtpdb.core.logger import log

import uuid
import threading

#import pyarrow.flight as flight


# =========================
# Session Worker
# =========================

# class SessionWorker:
#
#     def __init__(self, session_id: str):
#         self.session_id = session_id
#
#     def execute(self, sql: str):
#         print(f"[{self.session_id}] {sql}")
#         return f"Executed: {sql}"



class SessionMiddleware(flight.ServerMiddleware):
    def __init__(self, session_id=None, session_token=None):
        self.session_id = session_id
        self.session_token = session_token

class SessionMiddlewareFactory(flight.ServerMiddlewareFactory):

    def start_call(self, info, headers):
        session_id = None
        session_token = None
        if "session-id" in headers:
            session_id = headers["session-id"][0]
        if "session-token" in headers:
            session_token = headers["session-token"][0]

        return SessionMiddleware(session_id, session_token)

class MdtpFlightServer(flight.FlightServerBase):

    def __init__(self, server, location):
        self.server = server
        kwargs = {
            "middleware": {
                "session": SessionMiddlewareFactory()
            }
        }
        if server.config.tls.enabled:
            cert = Path(server.config.tls.cert_file).read_bytes()
            key = Path(server.config.tls.key_file).read_bytes()
            kwargs["tls_certificates"] = [(cert, key)]
        super().__init__(location, **kwargs)

        self.workers = {}
        self.session_tokens = {}
        self.lock = threading.Lock()

    def _session_worker(self, context, session_id=None):
        """Resolve a session and verify its per-session secret."""
        mw = context.get_middleware("session")
        sid = session_id or (mw.session_id if mw is not None else None)
        token = mw.session_token if mw is not None else None

        with self.lock:
            worker = self.workers.get(sid) if sid else None
            expected = self.session_tokens.get(sid) if sid else None

        if worker is None:
            raise flight.FlightServerError("session not found")
        if not expected or not token or not hmac.compare_digest(str(token), expected):
            raise flight.FlightServerError("invalid session token")
        return worker

    def do_action(self, context, action):

        # LOGIN: body is optional JSON {"user", "database", "schema"}
        if action.type == "login":
            payload = self._json_payload(action, "login")

            user = payload.get("user")
            password = payload.get("password")

            # When the catalog has users, the Flight port also requires a
            # user/password pair; otherwise PG authentication could be bypassed.
            if self.server.users_configured():
                metrics = getattr(self.server, "metrics", None)
                if not user:
                    if metrics is not None:
                        metrics.auth_failure("invalid")
                    raise flight.FlightServerError(
                        "login requires user/password"
                    )
                if not self.server.authenticate(user, password or ""):
                    if metrics is not None:
                        metrics.auth_failure("invalid")
                    raise flight.FlightServerError("authentication failed")

            plan = self.server.resource_manager.plan

            with self.lock:
                if len(self.workers) >= plan.max_sessions:
                    raise flight.FlightServerError(
                        f"too many sessions (max {plan.max_sessions})"
                    )

            worker = SQLSessionWorker(
                self.server.metadata_service.endpoint,
                user=user,
                database=payload.get("database"),
                schema=payload.get("schema") or DEFAULT_SCHEMA,
                client=payload.get("client"),
                memory_limit_bytes=plan.memory_per_share_bytes,
                threads=plan.threads_per_share,
                sessions_dir=str(self.server.sessions_dir),
                s3_config=self.server.config.s3,
            )

            session_id = worker.session.session_id
            session_token = secrets.token_urlsafe(32)
            with self.lock:
                self.workers[session_id] = worker
                self.session_tokens[session_id] = session_token

            yield flight.Result(
                json.dumps(
                    {
                        "session_id": session_id,
                        "session_token": session_token,
                    }
                ).encode()
            )
            return

        # HEALTH: server status and counters.
        if action.type == "health":
            yield flight.Result(json.dumps(self.server.health()).encode())
            return

        # CREATE USER: catalog user management (superuser only once users exist).
        if action.type == "create_user":
            payload = self._json_payload(action, "create_user")
            caller = self._session_worker(context)
            if self.server.user_must_change_password(caller.session.user):
                raise flight.FlightServerError(
                    "password change required before user management"
                )
            if self.server.users_configured() and not self.server.is_superuser(
                caller.session.user
            ):
                raise flight.FlightServerError(
                    "create_user requires a superuser"
                )

            try:
                result = self.server.create_user(
                    name=str(payload.get("user") or ""),
                    password=str(payload.get("password") or ""),
                    is_superuser=bool(payload.get("superuser", False)),
                    update=bool(payload.get("update", False)),
                )
            except Exception as exc:
                raise flight.FlightServerError(str(exc)) from exc

            yield flight.Result(json.dumps(result).encode())
            return

        # COMPACT: manual compaction run.
        if action.type == "compact":
            payload = self._json_payload(action, "compact")
            worker = self._session_worker(context)

            if self.server.users_configured() and not self.server.is_superuser(
                worker.session.user
            ):
                raise flight.FlightServerError(
                    "compact requires a superuser"
                )

            try:
                result = self.server.compact(payload)
            except Exception as exc:
                log.info("flight: compact failed: %s", exc)
                raise flight.FlightServerError(str(exc)) from exc

            yield flight.Result(json.dumps(result).encode())
            return

        # BACKUP METADATA: standalone DuckDB catalog without parquet data.
        if action.type == "backup_metadata":
            payload = self._json_payload(action, "backup_metadata")
            worker = self._session_worker(context)

            if self.server.users_configured() and not self.server.is_superuser(
                worker.session.user
            ):
                raise flight.FlightServerError(
                    "backup_metadata requires a superuser"
                )

            try:
                result = self.server.backup_metadata(
                    str(payload.get("path") or ""),
                    user=worker.session.user,
                )
            except Exception as exc:
                log.info("flight: metadata backup failed: %s", exc)
                raise flight.FlightServerError(str(exc)) from exc

            yield flight.Result(json.dumps(result).encode())
            return

        # Catalog-managed partitions.
        if action.type in ("list_partitions", "add_partition", "drop_partition", "detach_partition"):
            payload = self._json_payload(action, action.type)
            worker = self._session_worker(context)
            payload.setdefault("database", worker.session.current_db)
            payload.setdefault("schema", worker.session.current_schema)
            if action.type == "list_partitions":
                result = self.server.node_list_partitions(
                    payload, user=worker.session.user
                )
            else:
                partition_action = {
                    "add_partition": "add",
                    "drop_partition": "drop",
                    "detach_partition": "detach",
                }[action.type]
                try:
                    result = self.server.node_partition_command(
                        payload, partition_action, user=worker.session.user
                    )
                except Exception as exc:
                    raise flight.FlightServerError(str(exc)) from exc
            yield flight.Result(json.dumps(result).encode())
            return

        # Flight equivalents of the catalog bootstrap DDL.
        if action.type in ("ensure_database", "register_folder"):
            payload = self._json_payload(action, action.type)
            worker = self._session_worker(context)
            try:
                if action.type == "ensure_database":
                    result = self.server.node_ensure_database(
                        payload, user=worker.session.user
                    )
                else:
                    payload.setdefault("database", worker.session.current_db)
                    payload.setdefault("schema", worker.session.current_schema)
                    result = self.server.node_register_folder(
                        payload, user=worker.session.user
                    )
            except Exception as exc:
                raise flight.FlightServerError(str(exc)) from exc
            yield flight.Result(json.dumps(result).encode())
            return

        # Server-to-server table transfer (source Flight -> this node).
        if action.type == "copy_table":
            payload = self._json_payload(action, "copy_table")
            worker = self._session_worker(context)
            try:
                result = self.server.node_copy_table(
                    payload, user=worker.session.user
                )
            except Exception as exc:
                log.info("flight: copy_table failed: %s", exc)
                raise flight.FlightServerError(str(exc)) from exc
            yield flight.Result(json.dumps(result).encode())
            return

        # Materialize a query into a permanent catalog table (CTAS-like).
        if action.type == "materialize":
            payload = self._json_payload(action, "materialize")
            worker = self._session_worker(context)
            if self.server.user_must_change_password(worker.session.user):
                raise flight.FlightServerError(
                    "password change required before materialize"
                )
            try:
                result = self.server.materialize(
                    payload,
                    worker.session.session_id,
                    user=worker.session.user,
                )
            except Exception as exc:
                log.info("flight: materialize failed: %s", exc)
                raise flight.FlightServerError(str(exc)) from exc
            yield flight.Result(json.dumps(result).encode())
            return

        # Catalog inventory / part metadata / column statistics.
        if action.type in ("list_tables", "table_parts", "table_stats"):
            payload = self._json_payload(action, action.type)
            worker = self._session_worker(context)
            payload.setdefault("database", worker.session.current_db)
            if action.type in ("table_parts", "table_stats"):
                payload.setdefault("schema", worker.session.current_schema)
            try:
                if action.type == "list_tables":
                    result = self.server.node_list_tables(
                        payload, user=worker.session.user
                    )
                elif action.type == "table_parts":
                    result = self.server.node_table_parts(
                        payload, user=worker.session.user
                    )
                else:
                    result = self.server.node_table_stats(
                        payload, user=worker.session.user
                    )
            except Exception as exc:
                log.info("flight: %s failed: %s", action.type, exc)
                raise flight.FlightServerError(str(exc)) from exc
            yield flight.Result(json.dumps(result).encode())
            return

        # Execute a fragment and return fact/progress statistics as JSON.
        if action.type == "execute_fragment":
            payload = self._json_payload(action, "execute_fragment")
            worker = self._session_worker(context)
            sql = str(payload.get("sql") or "").strip()
            if not sql:
                raise flight.FlightServerError(
                    "execute_fragment requires 'sql'"
                )
            query_id = str(uuid.uuid4())
            started = time.perf_counter()
            rows = 0
            bytes_ = 0
            self.server.assign_session_resources(worker)
            try:
                worker.exec_sql(sql)
                schema, generator = worker.get_schema_and_batches()
                for batch in generator:
                    rows += batch.num_rows
                    bytes_ += batch.nbytes
                result = {
                    "query_id": query_id,
                    "done": True,
                    "rows": rows,
                    "bytes": bytes_,
                    "elapsed_seconds": round(time.perf_counter() - started, 6),
                    "schema": [
                        {"name": field.name, "type": str(field.type)}
                        for field in schema
                    ],
                }
            except Exception as exc:
                log.info("flight: execute_fragment failed: %s", exc)
                raise flight.FlightServerError(str(exc)) from exc
            yield flight.Result(json.dumps(result).encode())
            return

        # CANCEL: stop the query running in a session.
        if action.type == "cancel":
            payload = self._json_payload(action, "cancel")
            caller = self._session_worker(context)
            target_id = payload.get("session_id") or caller.session.session_id

            requester = caller.session.user

            try:
                result = self.server.cancel_query(target_id, requester)
            except LookupError as exc:
                raise flight.FlightServerError(str(exc)) from exc
            except Exception as exc:
                raise flight.FlightServerError(str(exc)) from exc

            yield flight.Result(json.dumps(result).encode())
            return

        # KILL: forcibly terminate another session and its DuckDB child.
        if action.type == "kill":
            payload = self._json_payload(action, "kill")
            caller = self._session_worker(context)
            target_id = payload.get("session_id") or caller.session.session_id

            try:
                result = self.server.kill_session(
                    target_id,
                    caller.session.user,
                    caller_session_id=caller.session.session_id,
                )
            except LookupError as exc:
                raise flight.FlightServerError(str(exc)) from exc
            except Exception as exc:
                raise flight.FlightServerError(str(exc)) from exc

            yield flight.Result(json.dumps(result).encode())
            return

        # LOGOUT: body is session_id; closes the session process.
        if action.type == "logout":
            session_id = action.body.to_pybytes().decode()
            worker = self._session_worker(context, session_id)

            with self.lock:
                self.workers.pop(session_id, None)
                self.session_tokens.pop(session_id, None)

            worker.close()
            log.info("flight: closed session %s", session_id)

            yield flight.Result(b"")
            return

        # All other commands require a session-id
        # middleware = context.get_middleware("session")
        #
        # session_id = middleware.session_id
        #
        # if session_id not in self.sessions:
        #     raise KeyError("Invalid session")
        #
        # worker = self.sessions[session_id]
        #
        # # EXECUTE
        # if action.type == "execute":
        #
        #     sql = action.body.to_pybytes().decode()
        #
        #     result = worker.execute(sql)
        #
        #     yield flight.Result(result.encode())

    @staticmethod
    def _json_payload(action, what: str) -> dict:
        raw = action.body.to_pybytes()
        if not raw:
            return {}

        try:
            payload = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise flight.FlightServerError(
                f"{what} payload must be JSON: {exc}"
            ) from exc

        if not isinstance(payload, dict):
            raise flight.FlightServerError(
                f"{what} payload must be a JSON object"
            )

        return payload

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
                "list_partitions",
                "List catalog partitions. Body: JSON {database?, schema?, table?}",
            ),
            flight.ActionType(
                "add_partition",
                "Add a partition. Body: JSON {database, schema, table, name, lower, upper | values}",
            ),
            flight.ActionType(
                "drop_partition",
                "Drop a partition. Body: JSON {database, schema, table, name}",
            ),
            flight.ActionType(
                "detach_partition",
                "Detach a partition. Body: JSON {database, schema, table, name, target}",
            ),
            flight.ActionType(
                "ensure_database",
                "Create a database if missing. Body: JSON {name, location?}",
            ),
            flight.ActionType(
                "register_folder",
                "Register an external parquet folder. Body: JSON {database?, schema?, table, location, tags?}",
            ),
            flight.ActionType(
                "copy_table",
                "Copy a table from another Flight node. Body: JSON {source_uri, source_user, source_password, source_database, source_schema, source_table, target_database, target_schema, target_table, mode}",
            ),
            flight.ActionType(
                "materialize",
                "Materialize SQL/CTAS into a table. Body: JSON {database, schema, table, sql, mode}",
            ),
            flight.ActionType(
                "list_tables",
                "List accessible tables. Body: JSON {database?, schema?}",
            ),
            flight.ActionType(
                "table_parts",
                "List table files/parts with parquet statistics. Body: JSON {database?, schema?, table?, limit?}",
            ),
            flight.ActionType(
                "table_stats",
                "Approximate column statistics. Body: JSON {database, schema, table, columns?, sample_rows?}",
            ),
            flight.ActionType(
                "execute_fragment",
                "Execute SQL and return rows/bytes/elapsed facts. Body: JSON {sql}",
            ),
            flight.ActionType(
                "cancel",
                "Cancel a running query. Body: JSON {session_id}",
            ),
            flight.ActionType(
                "kill",
                "Terminate a session and its DuckDB child. Body: JSON {session_id}",
            ),
        ]

    def do_put(self, context, descriptor, reader, writer):
        """
        Data loading: the command body is JSON {"database", "schema", "table"}.

        Accepts an Arrow stream, writes parquet into the table folder and
        registers the table in the catalog if it is not there yet.
        """
        try:
            payload = json.loads(descriptor.command.decode() or "{}")
        except (TypeError, ValueError) as exc:
            raise flight.FlightServerError(
                f"do_put: command must be JSON: {exc}"
            ) from exc

        if not isinstance(payload, dict):
            raise flight.FlightServerError("do_put: command must be a JSON object")

        worker = self._session_worker(context)
        user = worker.session.user
        if self.server.user_must_change_password(user):
            raise flight.FlightServerError(
                "password change required: use ALTER USER current_user WITH PASSWORD"
            )
        metrics = getattr(self.server, "metrics", None)
        started = time.perf_counter()

        total_rows = 0
        total_bytes = 0
        result = None
        batch_count = 0
        try:
            # Consume the Arrow stream one record batch at a time.  The
            # previous implementation called reader.read_all() and therefore
            # held the complete subset in server memory.
            for chunk in reader:
                batch = getattr(chunk, "data", chunk)
                if not isinstance(batch, pa.RecordBatch):
                    continue
                table = pa.Table.from_batches([batch])
                if table.num_rows == 0:
                    continue
                batch_payload = dict(payload)
                if batch_count:
                    # Only the first batch may overwrite; subsequent batches
                    # append to the table just created/replaced.
                    batch_payload["mode"] = "append"
                result = self.server.ingest_table(
                    batch_payload, table, user=user
                )
                total_rows += table.num_rows
                total_bytes += table.nbytes
                batch_count += 1

            if batch_count == 0:
                schema = getattr(reader, "schema", None)
                if schema is None or len(schema) == 0:
                    raise flight.FlightServerError(
                        "do_put: stream contained no columns"
                    )
                result = self.server.ingest_table(
                    payload,
                    pa.Table.from_batches([], schema=schema),
                    user=user,
                )

            result = dict(result or {})
            result["rows"] = total_rows
            result["bytes"] = total_bytes
            if batch_count:
                result["files"] = result.get("files") or (
                    [result["file"]] if result.get("file") else []
                )
        except Exception as exc:
            if metrics is not None:
                metrics.ingest_finished(
                    "error", time.perf_counter() - started
                )
            log.info("flight: ingest failed: %s", exc)
            if isinstance(exc, flight.FlightServerError):
                raise
            raise flight.FlightServerError(str(exc)) from exc

        if metrics is not None:
            metrics.ingest_finished(
                "ok",
                time.perf_counter() - started,
                rows=int(total_rows),
                bytes_=int(total_bytes),
            )

        writer.write(json.dumps(result).encode())
        log.info(
            "flight: ingested %s row(s) into %s.%s",
            result.get("rows"),
            result.get("schema"),
            result.get("table"),
        )

    def get_flight_info(self, context, descriptor):
        worker = self._session_worker(context)
        sql = descriptor.command.decode()

        if (
            self.server.user_must_change_password(worker.session.user)
            and not before_password_change_allowed(sql)
        ):
            raise flight.FlightServerError(
                "password change required: use ALTER USER current_user WITH PASSWORD"
            )

        # Flight SQL CTAS: materialize server-side and return an empty result.
        if parse_create_table_as(sql) is not None:
            try:
                self.server.materialize(
                    {"sql": sql, "database": worker.session.current_db},
                    worker.session.session_id,
                    user=worker.session.user,
                )
            except Exception as exc:
                raise flight.FlightServerError(str(exc)) from exc
            schema = pa.schema([])
            ticket = str(uuid.uuid4())
            worker.pending[ticket] = flight.GeneratorStream(
                schema, iter(())
            )
            return flight.FlightInfo(
                schema,
                descriptor,
                [flight.FlightEndpoint(flight.Ticket(ticket.encode()), [])],
                -1,
                -1,
            )

        # mdp.* system views live in the parent process, not in the session DB.
        if is_system_query(sql):
            try:
                table = self.server.system_query(sql, worker.session.user)
            except Exception as exc:
                raise flight.FlightServerError(str(exc)) from exc
            schema = table.schema
            ticket = str(uuid.uuid4())
            worker.pending[ticket] = flight.GeneratorStream(
                schema, iter(table.to_batches())
            )
            return flight.FlightInfo(
                schema,
                descriptor,
                [flight.FlightEndpoint(flight.Ticket(ticket.encode()), [])],
                -1,
                -1,
            )

        # The resource share depends on the number of concurrently running queries.
        self.server.assign_session_resources(worker)

        metrics = getattr(self.server, "metrics", None)
        started = time.perf_counter()
        if metrics is not None:
            metrics.query_started("flight")
        try:
            worker.exec_sql(sql)
        except Exception:
            if metrics is not None:
                metrics.query_finished(
                    "flight", "error", time.perf_counter() - started, "XX000"
                )
            raise
        else:
            if metrics is not None:
                metrics.query_finished(
                    "flight", "ok", time.perf_counter() - started
                )

        schema, generator = worker.get_schema_and_generator()
        ticket = str(uuid.uuid4())

        worker.pending[ticket] = generator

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

    def do_get(self, context, ticket):
        worker = self._session_worker(context)

        generator = worker.pending.pop(
            ticket.ticket.decode()
        )

        return generator #flight.RecordBatchStream(reader)




# =========================
# Run Server
# =========================


    # def get_flight_info(self, context, descriptor):
    #     sql = descriptor.command.decode()
    #     log.info("QUERY REGISTER: %s", sql)
    #     query_id = str(uuid.uuid4())
    #     log.info("QUERY ID: %s", query_id)
    #     self.queries[query_id] = sql
    #     ticket = flight.Ticket(query_id.encode())
    #     endpoint = flight.FlightEndpoint(ticket, [self.location])
    #     return flight.FlightInfo(pa.schema([]), descriptor, [endpoint], -1, -1)
    #
    # def do_get(self, context, ticket):
    #     query_id = ticket.ticket.decode()
    #     sql = self.queries.pop(query_id)
    #     log.info("EXECUTE: %s", sql)
    #     table = self.executor.execute(sql)
    #     log.info("DONE rows=%s columns=%s", table.num_rows, len(table.column_names))
    #     return flight.RecordBatchStream(table)
