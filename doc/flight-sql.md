# Arrow Flight SQL

Type behavior for the new types: [Flight SQL JDBC](clients/flight-sql-jdbc.md).

MDTPDB exposes a standard Arrow Flight SQL layer on the same Flight listener as
the existing custom Arrow Flight API. Standard Flight SQL protobuf messages are
placed in `FlightDescriptor.command` / Flight actions; the legacy raw SQL and
JSON actions continue to work.

Flight SQL is the preferred SQL interface for columnar and Arrow-native
workloads: it was designed specifically for columnar databases and transfers
results as Arrow columnar batches. PostgreSQL wire remains the compatibility
path for existing PostgreSQL tools.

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
session query context. SQL `USE <database>` (and `USE DATABASE <database>`)
switches the current database in an existing session as an update command, for
example through JDBC `Statement.executeUpdate("USE analytics")`.

JDBC clients can select the initial database with the `catalog` connection
parameter, for example
`jdbc:arrow-flight-sql://HOST:PORT/?useEncryption=false&catalog=mydb`.
Use `catalog`, not `database`: the Arrow Flight SQL JDBC driver treats unknown
URL parameters as gRPC headers. DBeaver can set this in the connection URL or
as a driver property; after changing it, reconnect.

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
- `CancelFlightInfo` for in-flight queries;
- `GetSchema` for queries and prepared statements.

Prepared statements support bind parameters through
`CommandPreparedStatementQuery` / `CommandPreparedStatementUpdate` `DoPut`
parameter batches. A query execution accepts one parameter set; updates accept
multiple bound parameter sets and execute them in order. Transactions and
savepoints are not advertised and are rejected.

`mdp.*` system views are queryable through `CommandStatementQuery` (and the
legacy raw query path). They are routed to the coordinator system-query engine
instead of a session worker; see [Typed MDTP Flight API](flight-api.md) for
discovery and the other administrative APIs.

Simple MDTP SQL info calls also work through Flight SQL, e.g.
`SELECT mdp_version()`, `SELECT mdp_duckdb_version()`, `SELECT mdp_current_user()`,
`SELECT mdp_session_id()`,
`SELECT mdp_catalog_version()`, `SELECT mdp_is_superuser()` and
`SELECT mdp_uptime_seconds()`. Simple lists of such calls can be combined in
one SELECT, e.g. `SELECT mdp_version() AS version, mdp_current_user() AS who`.
They use the same protocol-neutral evaluator as the PostgreSQL frontend.

Administrative SQL is available to DBeaver/Flight SQL clients too:

```sql
CREATE USER analyst WITH PASSWORD 'Password1!';
ALTER USER analyst WITH PASSWORD 'Password2!';
CREATE ROLE readers;
GRANT readers TO analyst;
REVOKE readers FROM analyst;
DROP ROLE readers;
DROP USER analyst;

SELECT * FROM mdp.users;
SELECT * FROM mdp.settings;
SELECT * FROM mdp.compatibility;
SELECT * FROM mdp.server_info;
SELECT * FROM mdp.replication_status;
SELECT * FROM mdp.system_views;
SELECT * FROM mdp.roles;

SELECT * FROM mdp_backup_metadata('/backup/catalog.duckdb');
SELECT * FROM mdp_import_duckdb('/import/source.duckdb', 'imported');
SELECT * FROM mdp_dml_wal_reset('RESET');
SELECT * FROM mdp_compact('main', 'public', 'events', true);
SELECT * FROM mdp_cancel('<session_id>');
SELECT * FROM mdp_cancel_dml('<operation_id>');
SELECT * FROM mdp_kill('<session_id>');
```

The SQL surface and the typed Flight API call the same server/catalog
operations.

Session-local temporary tables work through standard Flight SQL updates too:

```sql
CREATE TEMP TABLE temp_orders AS
SELECT * FROM public.orders WHERE created_at >= current_date;
INSERT INTO temp_orders VALUES (...);
SELECT count(*) FROM temp_orders;
DROP TABLE temp_orders;
```

`CommandGetDbSchemas` and `CommandGetTables` expose the global `mdp` schema and
its system views under each catalog, so they appear in DBeaver's object tree.
Catalog-qualified names such as `main.mdp.sessions` are accepted.

## Arrow tables

All metadata, query results and ingest streams use Arrow. DDL/DML results use
the standard `DoPutUpdateResult`; Flight SQL metadata commands return the
standard Arrow schemas.

The standard Python ADBC Flight SQL driver 1.13.0 has been exercised against
the server for connection/metadata discovery, ad-hoc queries, parameterized
prepared queries, parameterized updates and `executemany` updates.

## Compatibility boundary

The custom MDTPDB Arrow Flight API and the Flight SQL API share one listener;
command/ticket/action names determine the handler. Existing raw SQL (`SELECT`
in `FlightDescriptor.command`) and custom JSON actions remain unchanged.
