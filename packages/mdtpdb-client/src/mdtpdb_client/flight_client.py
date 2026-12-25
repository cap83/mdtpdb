# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Arrow Flight client for MDTPDB."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Literal

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.flight as flight
import pyarrow.ipc as ipc

from .typed_api import TypedFlightApi

if TYPE_CHECKING:
    import pandas as pd

Compression = Literal["lz4", "zstd"]


def _union_json_values(column) -> list[str | None]:
    """Render Arrow union values as tag-preserving JSON strings for pandas."""

    chunks = column.chunks if isinstance(column, pa.ChunkedArray) else [column]
    result: list[str | None] = []
    for chunk in chunks:
        if not pa.types.is_union(chunk.type):
            result.extend(chunk.to_pylist())
            continue
        names = [
            chunk.type.field(index).name
            for index in range(chunk.type.num_fields)
        ]
        code_to_index = {
            int(code): index
            for index, code in enumerate(chunk.type.type_codes)
        }
        valid = chunk.is_valid().to_pylist()
        codes = chunk.type_codes.to_pylist()
        mode = chunk.type.mode
        offsets = chunk.offsets.to_pylist() if mode == "dense" else None
        children = [
            chunk.field(index) for index in range(chunk.type.num_fields)
        ]
        for row, code in enumerate(codes):
            if not valid[row]:
                result.append(None)
                continue
            index = code_to_index[int(code)]
            child_row = offsets[row] if offsets is not None else row
            value = children[index][child_row].as_py()
            result.append(
                json.dumps(
                    {names[index]: value},
                    ensure_ascii=False,
                    default=str,
                )
            )
    return result


def _table_for_pandas(table: pa.Table) -> pa.Table:
    """Make Arrow-only values representable by pandas without changing query().

    ``time64[ns]`` cannot be converted to pandas when it has sub-microsecond
    nanoseconds, and sparse/dense unions have no pandas block. Both are exposed
    as strings in the pandas convenience API; ``query()`` keeps the native Arrow
    types.
    """

    fields = []
    arrays = []
    changed = False
    for index, field in enumerate(table.schema):
        column = table.column(index)
        data_type = field.type
        if pa.types.is_time64(data_type) and data_type.unit == "ns":
            column = pc.cast(column, pa.string())
            data_type = pa.string()
            changed = True
        elif pa.types.is_union(data_type):
            column = pa.array(_union_json_values(column), type=pa.string())
            data_type = pa.string()
            changed = True
        fields.append(
            pa.field(
                field.name,
                data_type,
                nullable=field.nullable,
                metadata=field.metadata,
            )
        )
        arrays.append(column)
    if not changed:
        return table
    return pa.Table.from_arrays(
        arrays,
        schema=pa.schema(fields, metadata=table.schema.metadata),
    )


class SessionClientMiddleware(flight.ClientMiddleware):
    """Attach the MDTPDB session headers to every outgoing Flight call."""

    def __init__(self, factory: SessionClientMiddlewareFactory):
        self.factory = factory

    def sending_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.factory.session_id:
            headers["session-id"] = self.factory.session_id
        if self.factory.session_token:
            headers["session-token"] = self.factory.session_token
        return headers

    def received_headers(self, headers) -> None:
        pass


class SessionClientMiddlewareFactory(flight.ClientMiddlewareFactory):
    """Hold the current session id/token for one client."""

    def __init__(self):
        self.session_id: str | None = None
        self.session_token: str | None = None

    def start_call(self, info) -> SessionClientMiddleware:
        return SessionClientMiddleware(self)


class MdtpFlightClient:
    """Client for the MDTPDB Arrow Flight API.

    One client represents one session. Use it as a context manager so the
    server session is always logged out::

        with MdtpFlightClient("grpc://127.0.0.1:8815") as client:
            client.login(user="admin", password="secret", database="demo")
            print(client.query("select 1"))

    ``put()`` may compress uploaded Arrow record batches with ``lz4`` or
    ``zstd``. Query result batches are currently sent uncompressed by the
    server.
    """

    def __init__(self, uri: str, tls_root_certs: bytes | None = None):
        self.middleware = SessionClientMiddlewareFactory()

        kwargs: dict[str, Any] = {"middleware": [self.middleware]}
        if tls_root_certs is not None:
            kwargs["tls_root_certs"] = tls_root_certs

        self.client = flight.FlightClient(uri, **kwargs)
        self._user: str | None = None
        self._database: str | None = None
        self._schema: str | None = None
        self._typed_api: TypedFlightApi | None = None

    @property
    def typed(self) -> TypedFlightApi:
        """Typed MDTP Flight API bound to this client/session."""
        if self._typed_api is None:
            self._typed_api = TypedFlightApi(self)
        return self._typed_api

    @property
    def session_id(self) -> str | None:
        """Current server session id, or ``None`` before login."""
        return self.middleware.session_id

    @property
    def is_authenticated(self) -> bool:
        """Whether a server session has been opened."""
        return self.middleware.session_id is not None

    @property
    def user(self) -> str | None:
        """Username passed to the last successful ``login()``."""
        return self._user

    @property
    def database(self) -> str | None:
        """Database selected by the last successful ``login()``."""
        return self._database

    @property
    def schema(self) -> str | None:
        """Schema selected by the last successful ``login()``."""
        return self._schema

    def __enter__(self) -> MdtpFlightClient:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def login(
        self,
        user: str | None = None,
        password: str | None = None,
        database: str | None = None,
        schema: str | None = None,
        client: str | None = None,
    ) -> str:
        """Open a session and remember its database/schema for later calls."""
        payload: dict[str, Any] = {}

        if user is not None:
            payload["user"] = user
        if password is not None:
            payload["password"] = password
        if client is not None:
            payload["client"] = client
        if database is not None:
            payload["database"] = database
        if schema is not None:
            payload["schema"] = schema

        body = json.dumps(payload).encode() if payload else b""

        result = next(self.client.do_action(flight.Action("login", body)))

        raw = result.body.to_pybytes().decode()
        try:
            response = json.loads(raw)
        except (TypeError, ValueError):
            response = None

        if isinstance(response, dict) and response.get("session_id"):
            session_id = str(response["session_id"])
            self.middleware.session_id = session_id
            self.middleware.session_token = response.get("session_token")
        else:
            # Compatibility with pre-token servers.
            session_id = raw
            self.middleware.session_id = session_id
            self.middleware.session_token = None

        self._user = user
        self._database = database
        self._schema = schema
        return session_id

    def put(
        self,
        table: pa.Table,
        name: str,
        database: str | None = None,
        schema: str | None = None,
        mode: str = "append",
        compression: Compression | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Upload a table to the server (``do_put`` -> parquet + catalog).

        ``database`` and ``schema`` default to the values selected by the last
        successful ``login()``. ``compression`` may be ``"lz4"`` or ``"zstd"``
        to compress Arrow record batch buffers on the wire. Pass a stable
        ``request_id`` to make retries idempotent.
        """
        if compression is not None:
            compression = compression.lower()  # type: ignore[assignment]
        if compression not in (None, "lz4", "zstd"):
            raise ValueError(
                'compression must be one of None, "lz4", "zstd"'
            )

        if database is None:
            database = self._database
        if schema is None:
            schema = self._schema

        payload: dict[str, Any] = {"table": name, "mode": mode}
        if database is not None:
            payload["database"] = database
        if schema is not None:
            payload["schema"] = schema
        if request_id is not None:
            payload["request_id"] = request_id

        descriptor = flight.FlightDescriptor.for_command(
            json.dumps(payload).encode()
        )

        options = None
        if compression is not None:
            options = flight.FlightCallOptions(
                write_options=ipc.IpcWriteOptions(compression=compression)
            )

        writer, reader = self.client.do_put(
            descriptor, table.schema, options=options
        )

        metadata = None
        try:
            writer.write_table(table)
            # Half-close: the server stops reading and sends metadata
            # without waiting for the stream to be fully closed.
            writer.done_writing()
            metadata = reader.read()
        finally:
            writer.close()

        raw = metadata.to_pybytes() if metadata is not None else b""
        return json.loads(raw or b"{}")

    def cancel(self, session_id: str | None = None) -> dict[str, Any]:
        """Cancel a running query (own session by default)."""
        payload: dict[str, Any] = {}
        if session_id is not None:
            payload["session_id"] = session_id

        body = json.dumps(payload).encode() if payload else b""
        result = next(self.client.do_action(flight.Action("cancel", body)))
        return json.loads(result.body.to_pybytes() or b"{}")

    def health(self) -> dict[str, Any]:
        """Return server health/state; does not require a session."""
        result = next(self.client.do_action(flight.Action("health", b"")))
        return json.loads(result.body.to_pybytes() or b"{}")

    def create_user(
        self,
        user: str,
        password: str,
        superuser: bool = False,
        update: bool = False,
    ) -> dict[str, Any]:
        """Create or update a catalog user (requires a superuser session)."""
        payload = {
            "user": user,
            "password": password,
            "superuser": bool(superuser),
            "update": bool(update),
        }
        result = next(
            self.client.do_action(
                flight.Action("create_user", json.dumps(payload).encode())
            )
        )
        return json.loads(result.body.to_pybytes() or b"{}")

    def compact(
        self,
        database: str | None = None,
        schema: str | None = None,
        table: str | None = None,
        force: bool = True,
    ) -> dict[str, Any]:
        """Run compaction manually (one table or the whole database)."""
        payload: dict[str, Any] = {"force": bool(force)}
        if database is not None:
            payload["database"] = database
        if schema is not None:
            payload["schema"] = schema
        if table is not None:
            payload["table"] = table

        result = next(
            self.client.do_action(
                flight.Action("compact", json.dumps(payload).encode())
            )
        )
        return json.loads(result.body.to_pybytes() or b"{}")

    def backup_metadata(self, path: str) -> dict[str, Any]:
        """Create a standalone metadata-only DuckDB catalog backup.

        ``path`` is a path on the server host/container. The file contains
        catalog users, roles, grants and table metadata, but no parquet data.
        """
        result = next(
            self.client.do_action(
                flight.Action(
                    "backup_metadata",
                    json.dumps({"path": str(path)}).encode(),
                )
            )
        )
        return json.loads(result.body.to_pybytes() or b"{}")

    def query_reader(self, sql: str) -> pa.RecordBatchReader:
        """Open a Flight query stream without reading all batches."""
        info = self.client.get_flight_info(
            flight.FlightDescriptor.for_command(sql.encode())
        )
        endpoint = info.endpoints[0]
        return self.client.do_get(endpoint.ticket)

    def query(self, sql: str) -> pa.Table:
        """Run SQL and materialize the result as an Arrow table."""
        return self.query_reader(sql).read_all()

    def execute(self, sql: str) -> pd.DataFrame:
        """Run SQL and return a pandas DataFrame.

        pandas is not a base dependency; install the ``pandas`` extra
        (``pip install "mdtpdb-client[pandas]"``) to use this method.
        """
        try:
            import pandas  # noqa: F401
        except ImportError as exc:
            raise ImportError(
                'execute() requires pandas; install '
                '"mdtpdb-client[pandas]"'
            ) from exc

        return _table_for_pandas(self.query(sql)).to_pandas()

    def close(self) -> None:
        """Close the current server session; alias for ``logout()``."""
        self.logout()

    def logout(self) -> None:
        """Close the server session (session process and shared memory)."""
        session_id = self.middleware.session_id
        try:
            if session_id:
                for _ in self.client.do_action(
                    flight.Action("logout", session_id.encode())
                ):
                    pass
        finally:
            self.middleware.session_id = None
            self.middleware.session_token = None
            self._user = None
            self._database = None
            self._schema = None
