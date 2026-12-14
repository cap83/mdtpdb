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

    def _action_json(self, action_type: str, payload: dict | None = None) -> dict:
        result = next(
            self.client.do_action(
                flight.Action(
                    action_type,
                    json.dumps(payload or {}).encode(),
                )
            )
        )
        return json.loads(result.body.to_pybytes() or b"{}")

    def list_partitions(
        self,
        database: str | None = None,
        schema: str | None = None,
        table: str | None = None,
    ) -> dict:
        payload = {}
        if database is not None:
            payload["database"] = database
        if schema is not None:
            payload["schema"] = schema
        if table is not None:
            payload["table"] = table
        return self._action_json("list_partitions", payload)

    def add_partition(
        self,
        database: str,
        schema: str,
        table: str,
        name: str,
        *,
        lower: str | None = None,
        upper: str | None = None,
        values: list[str] | None = None,
    ) -> dict:
        payload = {
            "database": database,
            "schema": schema,
            "table": table,
            "name": name,
        }
        if values is not None:
            payload["values"] = list(values)
        else:
            payload["lower"] = lower
            payload["upper"] = upper
        return self._action_json("add_partition", payload)

    def drop_partition(
        self,
        database: str,
        schema: str,
        table: str,
        name: str,
    ) -> dict:
        return self._action_json(
            "drop_partition",
            {"database": database, "schema": schema, "table": table, "name": name},
        )

    def detach_partition(
        self,
        database: str,
        schema: str,
        table: str,
        name: str,
        target: str,
    ) -> dict:
        return self._action_json(
            "detach_partition",
            {
                "database": database,
                "schema": schema,
                "table": table,
                "name": name,
                "target": target,
            },
        )

    def ensure_database(
        self,
        name: str,
        location: str | None = None,
    ) -> dict:
        payload = {"name": name}
        if location is not None:
            payload["location"] = location
        return self._action_json("ensure_database", payload)

    def register_folder(
        self,
        table: str,
        location: str,
        database: str | None = None,
        schema: str | None = None,
        tags: list[str] | None = None,
    ) -> dict:
        payload = {"table": table, "location": location}
        if database is not None:
            payload["database"] = database
        if schema is not None:
            payload["schema"] = schema
        if tags:
            payload["tags"] = list(tags)
        return self._action_json("register_folder", payload)

    def copy_table(
        self,
        source_uri: str,
        source_table: str,
        target_table: str,
        *,
        source_database: str | None = None,
        source_schema: str = "public",
        source_user: str | None = None,
        source_password: str | None = None,
        target_database: str | None = None,
        target_schema: str | None = None,
        mode: str = "create",
        sql: str | None = None,
    ) -> dict:
        payload = {
            "source_uri": source_uri,
            "source_table": source_table,
            "target_table": target_table,
            "source_schema": source_schema,
            "mode": mode,
        }
        for key, value in {
            "source_database": source_database,
            "source_user": source_user,
            "source_password": source_password,
            "target_database": target_database,
            "target_schema": target_schema,
            "sql": sql,
        }.items():
            if value is not None:
                payload[key] = value
        return self._action_json("copy_table", payload)

    def materialize(
        self,
        sql: str,
        table: str,
        database: str | None = None,
        schema: str | None = None,
        mode: str = "create",
    ) -> dict:
        """Materialize SQL (or a full CTAS) into a catalog table."""
        payload: dict = {"sql": sql, "table": table, "mode": mode}
        if database is not None:
            payload["database"] = database
        if schema is not None:
            payload["schema"] = schema
        return self._action_json("materialize", payload)

    def list_tables(
        self,
        database: str | None = None,
        schema: str | None = None,
    ) -> dict:
        payload = {}
        if database is not None:
            payload["database"] = database
        if schema is not None:
            payload["schema"] = schema
        return self._action_json("list_tables", payload)

    def table_parts(
        self,
        database: str | None = None,
        schema: str | None = None,
        table: str | None = None,
        limit: int = 1000,
    ) -> dict:
        payload: dict = {"limit": int(limit)}
        if database is not None:
            payload["database"] = database
        if schema is not None:
            payload["schema"] = schema
        if table is not None:
            payload["table"] = table
        return self._action_json("table_parts", payload)

    def table_stats(
        self,
        database: str,
        schema: str,
        table: str,
        columns: list[str] | None = None,
        sample_rows: int = 100_000,
    ) -> dict:
        payload = {
            "database": database,
            "schema": schema,
            "table": table,
            "sample_rows": int(sample_rows),
        }
        if columns:
            payload["columns"] = list(columns)
        return self._action_json("table_stats", payload)

    def execute_fragment(self, sql: str) -> dict:
        """Execute one fragment and return rows/bytes/elapsed facts."""
        return self._action_json("execute_fragment", {"sql": sql})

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

        table = self.query(sql)

        return table.to_pandas()