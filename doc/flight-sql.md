# Arrow Flight SQL

MDTPDB exposes a standard Arrow Flight SQL layer on the same Flight listener as
the existing custom Arrow Flight API. Standard Flight SQL protobuf messages are
placed in `FlightDescriptor.command` / Flight actions; the legacy raw SQL and
JSON actions continue to work.

## Authentication

The existing `login` action and `session-id` / `session-token` headers remain
available.

Standard header-based authentication is also supported:

- send the usual MDTPDB session token as
  `Authorization: Bearer <session_id>:<session_token>`;
- standard Flight SQL clients can perform the `authenticate_basic_token`
  handshake with a user/password; the server creates a session and returns a
  bearer token in the response headers.

The session created by the Basic handshake uses the configured default
database. Standard session actions `SetSessionOptions`, `GetSessionOptions`
and `CloseSession` are supported; `catalog` and `schema` options update the
session query context.

## Supported commands

Metadata (`GetFlightInfo` / `GetSchema` / `DoGet`):

- `CommandGetCatalogs`;
- `CommandGetDbSchemas`;
- `CommandGetTables` including `include_schema`;
- `CommandGetTableTypes`;
- `CommandGetSqlInfo`;
- `CommandGetPrimaryKeys`, `CommandGetExportedKeys`,
  `CommandGetImportedKeys`, `CommandGetCrossReference`;
- `CommandGetXdbcTypeInfo`.

The key and XDBC type commands currently return the standard empty schemas:
MDTPDB has no primary/foreign-key constraints and does not advertise XDBC type
metadata.

Query and update:

- `CommandStatementQuery` via `GetFlightInfo` + `DoGet`;
- `CommandStatementUpdate` via `DoPut` for catalog DDL, DML and CTAS;
- `CommandStatementIngest` via `DoPut` for Arrow bulk ingest;
- `CommandPreparedStatementQuery` and `CommandPreparedStatementUpdate`;
- actions `CreatePreparedStatement` and `ClosePreparedStatement`;
- actions `SetSessionOptions`, `GetSessionOptions`, `CloseSession`;
- `GetSchema` for queries and prepared statements.

Prepared statements execute SQL without bind parameters. Parameter binding is
not implemented yet; transactions and savepoints are not advertised and are
rejected.

## Arrow tables

All metadata, query results and ingest streams use Arrow. DDL/DML results use
the standard `DoPutUpdateResult`; Flight SQL metadata commands return the
standard Arrow schemas.

## Compatibility boundary

The custom MDTPDB Arrow Flight API and the Flight SQL API share one listener;
command/ticket/action names determine the handler. Existing raw SQL (`SELECT`
in `FlightDescriptor.command`) and custom JSON actions remain unchanged.
