import json

import pyarrow as pa
import pyarrow.flight as flight


class SessionClientMiddleware(
    flight.ClientMiddleware
):
    def __init__(self, factory):
        self.factory = factory

    def sending_headers(self):

        headers = {}
        if self.factory.session_id:
            headers["session-id"] = self.factory.session_id
        if self.factory.session_token:
            headers["session-token"] = self.factory.session_token
        return headers

    def received_headers(self, headers):
        pass


class SessionClientMiddlewareFactory(
    flight.ClientMiddlewareFactory
):
    def __init__(self):
        self.session_id = None
        self.session_token = None

    def start_call(self, info):
        return SessionClientMiddleware(self)


class MdtpFlightClient:

    def __init__(self, uri, tls_root_certs=None):

        self.middleware = (
            SessionClientMiddlewareFactory()
        )

        kwargs = {"middleware": [self.middleware]}
        if tls_root_certs is not None:
            kwargs["tls_root_certs"] = tls_root_certs

        self.client = flight.FlightClient(uri, **kwargs)

    def login(
        self,
        user: str | None = None,
        password: str | None = None,
        database: str | None = None,
        schema: str | None = None,
        client: str | None = None,
    ):
        payload = {}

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

        result = next(
            self.client.do_action(
                flight.Action("login", body)
            )
        )

        raw = result.body.to_pybytes().decode()
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            payload = None

        if isinstance(payload, dict) and payload.get("session_id"):
            self.middleware.session_id = str(payload["session_id"])
            self.middleware.session_token = payload.get("session_token")
        else:
            # Compatibility with pre-token servers.
            self.middleware.session_id = raw
            self.middleware.session_token = None

        return self.middleware.session_id

    def put(
        self,
        table: pa.Table,
        name: str,
        database: str | None = None,
        schema: str | None = None,
        mode: str = "append",
    ) -> dict:
        """Upload a table to the server (do_put -> parquet + catalog)."""
        payload = {"table": name, "mode": mode}
        if database is not None:
            payload["database"] = database
        if schema is not None:
            payload["schema"] = schema

        descriptor = flight.FlightDescriptor.for_command(
            json.dumps(payload).encode()
        )

        writer, reader = self.client.do_put(descriptor, table.schema)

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

    def cancel(self, session_id: str | None = None) -> dict:
        """Cancel a running query (own session by default)."""
        payload = {}
        if session_id is not None:
            payload["session_id"] = session_id

        body = json.dumps(payload).encode() if payload else b""
        result = next(
            self.client.do_action(flight.Action("cancel", body))
        )

        return json.loads(result.body.to_pybytes() or b"{}")

    def health(self) -> dict:
        result = next(self.client.do_action(flight.Action("health", b"")))
        return json.loads(result.body.to_pybytes() or b"{}")

    def create_user(
        self,
        user: str,
        password: str,
        superuser: bool = False,
        update: bool = False,
    ) -> dict:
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
    ) -> dict:
        """Run compaction manually (one table or the whole database)."""
        payload: dict = {"force": bool(force)}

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

    def backup_metadata(self, path: str) -> dict:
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

    def logout(self) -> None:
        """Close the server session (session process and shared memory)."""
        session_id = self.middleware.session_id
        if not session_id:
            return

        for _ in self.client.do_action(
            flight.Action("logout", session_id.encode())
        ):
            pass

        self.middleware.session_id = None
        self.middleware.session_token = None

    def query_reader(self, sql: str) -> pa.RecordBatchReader:
        """Open a Flight query stream without reading all batches."""
        info = self.client.get_flight_info(
            flight.FlightDescriptor.for_command(
                sql.encode()
            )
        )

        endpoint = info.endpoints[0]

        return self.client.do_get(endpoint.ticket)

    def query(self, sql: str) -> pa.Table:

        return self.query_reader(sql).read_all()

    def execute(self, sql: str):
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

        table = self.query(sql)

        return table.to_pandas()