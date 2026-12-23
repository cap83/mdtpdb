# Typed MDTP Flight API

The typed MDTP Flight API is an Arrow-native control and management API on the
same Flight listener as Flight SQL and the legacy custom Flight API. It uses
the `mdtpdb.flight` protobuf package and typed requests instead of JSON action
payloads.

The API version is the MDTPDB server version. There is no independent API
version before 1.0: `GetServerInfo` returns the same value in `server_version`
and `api_version`.

## Transport

- **Read commands** are packed into `FlightDescriptor.command` as
  `google.protobuf.Any` and read with `GetFlightInfo` / `GetSchema` / `DoGet`.
  Results are Arrow tables.
- **Mutations** use the Flight action `mdtpdb.flight.Command`. The action body
  is `Any(Request)` and the result is `Any(CommandResult)`.
- Authentication, session headers and Basic/Bearer tokens are the same as for
  the rest of the Flight endpoint.
- The generated protobuf source is `proto/MdtpFlight.proto`; the Python module
  is `mdtpdb.protocols.mdtp_flight.MdtpFlight_pb2`.

`CommandResult` contains a message, an affected count and an optional `detail`
message. For example, `SetSessionResources` returns
`SetSessionResourcesResult` in `detail`.

## Read commands

| Request | Arrow result |
|---|---|
| `GetServerInfoRequest` | `product_name`, `server_version`, `api_version`, `wire_protocol`, `capabilities`, `flight_sql`, `system_views`, `transactions_supported`, `substrait_supported`, `active_sessions`, `catalog_snapshot` |
| `ListSystemViewsRequest` | `name`, `description`, `example_sql` |
| `ListUsersRequest` | `name`, `oid`, `superuser`, `must_change_password`, `password_set` |
| `GetUserRequest` | Same columns as `ListUsers`; one row |
| `ListRolesRequest` | `role_name`, `member_name` |
| `GetRoleRequest` | Same columns as `ListRoles`; filtered role members |
| `GetSettingsRequest` | `name`, `value`, `category`, `mutable`, `restart_required`, `source`; optional `prefix` filter |
| `GetSessionResourcesRequest` | `memory_limit_bytes`, `threads`, `resource_mode`, `requested_memory_bytes`, `requested_threads` |
| `GetCompatibilityInfoRequest` | `feature`, `pg_syntax`, `flight_api`, `status`, `notes` |

`GetSettings` is read-only and exposes only a curated, non-secret allowlist of
configuration values. Runtime changes are not available in this API; session
resource limits are changed through `SetSessionResources` or SQL
`SET mdp_*`.

`ListUsers`, `ListRoles` and `GetSettings` require a superuser when users are
configured. `GetUser` also allows a user to read themself.

## Mutation commands

| Request | Result detail |
|---|---|
| `SetSessionResourcesRequest` | `SetSessionResourcesResult` |
| `CreateUserRequest` | — |
| `DropUserRequest` | — |
| `SetPasswordRequest` | — |
| `CreateRoleRequest` | — |
| `DropRoleRequest` | — |
| `GrantRoleRequest` | — |
| `RevokeRoleRequest` | — |
| `AlterDefaultPrivilegesRequest` | — |
| `BackupMetadataRequest` | `BackupMetadataResult` |
| `ImportDuckDBRequest` | `ImportDuckDBResult` |
| `ResetDmlWalRequest` | `ResetDmlWalResult` |
| `CancelQueryRequest` | — |
| `KillSessionRequest` | — |
| `CompactRequest` | — |

Administrative authorization remains in the server/catalog services. User
passwords are write-only and are never returned by read commands. Object
privileges can continue to be granted through the standard Flight SQL
`CommandStatementUpdate`.

### Session resources

`SetSessionResources` and `GetSessionResources` are symmetric commands for the
current session. Both expose effective and requested values:

```proto
message SessionResources {
  int64 memory_limit_bytes = 1;
  int32 threads = 2;
  string resource_mode = 3;
  int64 requested_memory_bytes = 4;
  int32 requested_threads = 5;
}
```

`SetSessionResourcesRequest` accepts optional memory/threads values plus
`reset_memory` / `reset_threads`. The same operation is available through
Flight SQL:

```sql
SET mdp_memory_limit = '4GB';
SET mdp_threads = 4;
```

## System views

All `mdp.*` system views are queryable through standard Flight SQL and through
the legacy raw Flight query path:

```sql
SELECT * FROM mdp.sessions;
SELECT * FROM mdp.active_queries;
SELECT * FROM mdp.dml_queue;
```

The gateway routes a query detected as a system query to the coordinator's
system-query engine instead of a session worker. `GetSchema` works for the same
queries. `ListSystemViews` provides discovery metadata for the views.

Current views include: `sessions`, `session_metrics`, `resources`,
`backup_manifest`, `active_queries`, `database_sizes`, `table_sizes`,
`system_metrics`, `privileges`, `default_privileges`, `roles`,
`compaction_status`, `compaction_tables`, `compaction_runs`,
`compaction_errors`, `compaction_files`, `dml_queue`, `dml_wal` and
`table_partitions`.

## PostgreSQL compatibility boundary

PostgreSQL compatibility remains in the PostgreSQL frontend. The typed Flight
API exposes the real server capabilities, not PostgreSQL wire shims:

- `mdp.*` → Flight SQL queries and `ListSystemViews`;
- `SET mdp_*` → `GetSessionResources` / `SetSessionResources` and Flight SQL
  `SET`;
- users and roles → typed user/role commands;
- backup/import/DML WAL/cancel/kill → typed admin commands;
- `pg_catalog` / `information_schema` → Flight SQL metadata commands;
- PostgreSQL `SHOW` / `SET` GUCs, `DISCARD`, `DEALLOCATE`, command tags and
  transaction control remain PG-wire compatibility only.

`GetCompatibilityInfo` reports the mapping and status for clients.

## Example: typed reads and commands

```python
from pyarrow import flight
from mdtpdb_client import MdtpFlightClient
from mdtpdb.protocols.mdtp_flight import MdtpFlight_pb2 as api
from mdtpdb.protocols.mdtp_flight.protocol import (
    COMMAND_ACTION,
    pack_message,
    unpack_result,
)

client = MdtpFlightClient("grpc://127.0.0.1:8815")
client.login(user="admin", password="secret")
raw_client = client.client

info = raw_client.get_flight_info(
    flight.FlightDescriptor.for_command(
        pack_message(api.GetServerInfoRequest())
    )
)
table = raw_client.do_get(info.endpoints[0].ticket).read_all()

request = api.SetSessionResourcesRequest(threads=2)
action = flight.Action(COMMAND_ACTION, pack_message(request))
raw = next(raw_client.do_action(action)).body.to_pybytes()
result = unpack_result(raw, api.CommandResult)
```

Use `SetSessionResourcesRequest(memory_limit_bytes=..., threads=...)` for a
typed update, then `GetSessionResourcesRequest` to read the effective and
requested state. The SQL form works through the Flight SQL client as well.

## Legacy actions

The existing custom Flight actions (`login`, `logout`, `health`, the raw JSON
`create_user`, `compact`, `backup_metadata`, `cancel` and `kill`) remain
available during migration. New clients should use the typed commands above.
Standard Flight SQL sessions continue to use the Flight SQL actions
`CreatePreparedStatement`, `ClosePreparedStatement`, `SetSessionOptions`,
`GetSessionOptions` and `CloseSession`.
