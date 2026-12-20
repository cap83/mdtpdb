# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

import json
import threading
from multiprocessing import shared_memory
from pathlib import Path

import pyarrow as pa
from pyarrow import flight

from mdtpdb.session.slots import read_slot_batch
from mdtpdb.storage.ingestion.ingest_worker import (
    SHM_BATCH_OVERHEAD_BYTES,
    SHM_BATCH_THRESHOLD_BYTES,
    IngestionWorkerClient,
)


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
    """Arrow Flight protocol adapter.

    All session, query and ingestion semantics live behind ``backend``. The
    coordinator passes its local FlightSessionService; a Flight gateway process
    passes an RPC backend with the same methods.
    """

    def __init__(self, backend, location, tls_config=None):
        self.backend = backend
        self._results = {}
        self._result_lock = threading.Lock()
        kwargs = {
            "middleware": {
                "session": SessionMiddlewareFactory()
            }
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
        body = action.body.to_pybytes().decode("utf-8")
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
        ]

    def do_put(self, context, descriptor, reader, writer):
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

        session_id, token = self._session_context(context)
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
            writer.write(json.dumps(result).encode())
            return

        info = self._call(
            "ingest_begin",
            payload,
            session_id,
            token,
            first_batch.schema,
        )
        if info.get("already_applied"):
            writer.write(json.dumps(info["result"]).encode())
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
                    shm_bytes=shm_bytes,
                )
            else:
                client.begin_file(
                    info["file_path"],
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

        writer.write(json.dumps(result).encode())

    def get_flight_info(self, context, descriptor):
        sql = descriptor.command.decode()
        session_id, token = self._session_context(context)
        result = self._call(
            "query_start",
            session_id,
            token,
            sql,
        )
        schema = result["schema"]
        ticket = result["ticket"]
        with self._result_lock:
            self._results[ticket] = {
                "schema": schema,
                "first_slot": result.get("first_slot"),
                "empty": bool(result.get("empty")),
            }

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
        session_id, token = self._session_context(context)
        key = ticket.ticket.decode()
        with self._result_lock:
            result = self._results.pop(key, None)
        if result is None:
            raise flight.FlightServerError("result ticket not found")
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
