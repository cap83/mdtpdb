# Interface compatibility

MDTPDB has two primary client interfaces — PostgreSQL wire and Arrow Flight —
and Flight exposes two contracts: standard Flight SQL and the typed MDTPDB
`mdtpdb.flight` API.

Statuses:

- ✅ — directly available;
- 🟡 — partial, limited, or available through another contract;
- ❌ — not available;
- — — not applicable to this interface.

This matrix describes the current `main` build. Update it when a command or
capability changes.

## Connection and session

| Capability | PostgreSQL wire | Flight SQL | Typed MDTP Flight | Notes |
|---|---|---|---|---|
| Password authentication | ✅ | ✅ | ✅ | Flight SQL: Basic handshake or Bearer; typed uses the same session. |
| TLS | ✅ | ✅ | ✅ | Listener-level configuration. |
| Session per connection | ✅ | ✅ | ✅ | PG connection → Flight session; Flight SQL uses its own session. |
| Catalog/schema in session context | ✅ | ✅ | 🟡 | PG: database from connection or SQL `USE`; Flight SQL: SQL `USE` or `SetSessionOptions`; typed inherits session, no dedicated command. |
| Cancel running query | ✅ | 🟡 | ✅ | PG: CancelRequest/`mdp_cancel`; Flight SQL: `CancelFlightInfo` (ticket-limited); typed: `CancelQuery`. |
| Kill session | ✅ | ❌ | ✅ | PG: `mdp_kill`; typed: `KillSession`. |
| Session resources (memory/threads) | ✅ | ✅ | ✅ | `SET mdp_memory_limit`/`mdp_threads`; typed: `GetSessionResources` / `SetSessionResources`. |
| Close session | ✅ | ✅ | 🟡 | PG: disconnect; Flight SQL: `CloseSession`; typed uses the standard `CloseSession` action. |
| Server settings: read | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp.settings` (superuser, curated); typed: `GetSettings`. |
| Server settings: write | ❌ | ❌ | ❌ | No runtime SetSetting; PG `SET` GUC is a no-op. |

## SQL and data

| Capability | PostgreSQL wire | Flight SQL | Typed MDTP Flight | Notes |
|---|---|---|---|---|
| SELECT / Arrow streaming | ✅ | ✅ | ❌ | Typed API is a control API, not a SQL client. |
| Catalog DDL | ✅ | ✅ | ❌ | Flight SQL: `CommandStatementUpdate`; DDL uses the shared dispatcher. |
| CTAS | ✅ | ✅ | ❌ | `CREATE TABLE ... AS SELECT`; request-id semantics are shared. |
| DML INSERT/UPDATE/DELETE | ✅ | ✅ | ❌ | PG: async DML + WAIT; Flight SQL update waits synchronously. |
| Temporary tables | ✅ | ✅ | ❌ | PG and Flight SQL updates support `CREATE TEMP TABLE`, temp DML and `DROP TABLE`; typed API has no temp tables. |
| Prepared statements and bind parameters | ✅ | ✅ | ❌ | Flight SQL: one parameter set for query; multiple for update. |
| Transactions | 🟡 | ❌ | ❌ | PG accepts BEGIN/COMMIT as compatibility tags; there are no real transactions. Savepoints are absent. |
| PostgreSQL compatibility SQL | ✅ | ❌ | ❌ | `SHOW`/`SET` GUC, `DISCARD`, `DEALLOCATE`, command tags, `pg_catalog`/`information_schema`. |
| `mdp_*()` SQL info functions | ✅ | ✅ | 🟡 | Simple `SELECT func() [AS alias]`; multiple info functions in one SELECT list are supported. |
| `mdp.*` system views through SQL | ✅ | ✅ | 🟡 | Typed: `ListSystemViews` plus specific typed commands, not arbitrary SQL. |
| Catalog/schema/table metadata | ✅ | ✅ | ❌ | PG: pg_catalog/information_schema; Flight SQL: `GetCatalogs`, `GetDbSchemas`, `GetTables`, `GetTableTypes`; `mdp.*` system views are also exposed in `GetDbSchemas`/`GetTables`. |
| SQL info / capabilities | 🟡 | ✅ | ✅ | PG: `mdp_*()`; Flight SQL: `GetSqlInfo`; typed: `GetServerInfo`, `GetCompatibilityInfo`. |
| Bulk Arrow ingest | ❌ | ✅ | ❌ | Flight SQL: `CommandStatementIngest`; legacy Flight `put` is also available. |

## Users, roles and privileges

| Capability | PostgreSQL wire | Flight SQL | Typed MDTP Flight | Notes |
|---|---|---|---|---|
| Create/drop user, set password | ✅ | ✅ | ✅ | PG/Flight SQL: SQL UPDATE; typed: `CreateUser`, `DropUser`, `SetPassword`. |
| List users | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp.users`; typed: `ListUsers`, `GetUser`. |
| Role management | ✅ | ✅ | ✅ | PG/Flight SQL: SQL UPDATE; typed: `CreateRole`, `DropRole`, `GrantRole`, `RevokeRole`. |
| Role list and membership | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp.roles`; typed: `ListRoles`, `GetRole`. |
| Object privileges `GRANT`/`REVOKE` | ✅ | ✅ | ❌ | Flight SQL: standard `CommandStatementUpdate`; typed does not duplicate it. |
| Default privileges | ✅ | ✅ | ✅ | PG: `mdp_alter_default_privileges`; Flight SQL: SQL parser; typed: `AlterDefaultPrivileges`. |
| Compatibility info | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp.compatibility`; typed: `GetCompatibilityInfo`. |

## Administration and operations

| Capability | PostgreSQL wire | Flight SQL | Typed MDTP Flight | Notes |
|---|---|---|---|---|
| Backup metadata | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp_backup_metadata()`; typed: `BackupMetadata`; legacy Flight JSON is also available. |
| Import DuckDB | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp_import_duckdb()`; typed: `ImportDuckDB`. |
| Reset DML WAL | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp_dml_wal_reset()`; typed: `ResetDmlWal`. |
| Manual compaction | ❌ | ✅ | ✅ | Flight SQL: `mdp_compact()`; typed: `Compact`; legacy Flight JSON is also available. |
| Cancel/kill | ✅ | ✅ | ✅ | PG/Flight SQL: SQL functions; typed: `CancelQuery`, `KillSession`; Flight SQL also has `CancelFlightInfo`. |
| Cancel DML job | ✅ | ✅ | ❌ | PG/Flight SQL: `mdp_cancel_dml()`; typed API does not expose it yet. |
| Health/server info | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp.server_info`; typed: `GetServerInfo`; legacy Flight `health` is also available. |
| System view discovery | ✅ | ✅ | ✅ | PG/Flight SQL: `mdp.system_views`; typed: `ListSystemViews`. |
| Backup manifest | ✅ | ✅ | ❌ | Through SQL: `mdp.backup_manifest`. |

## Legacy Flight API

The same listener still keeps transitional paths:

- raw SQL in `FlightDescriptor.command`;
- JSON actions `login`, `health`, `create_user`, `compact`, `backup_metadata`,
  `cancel`, `kill`.

They are not a separate matrix column: for new code, Flight SQL is the SQL
surface and `mdtpdb.flight` is the typed management surface. Legacy actions
remain for compatibility and later migration.

## Current real gaps

Priority list for availability work:

1. **Legacy JSON actions**: migrate remaining scenarios to typed/SQL APIs and
   remove transitional paths after stabilization.
2. **Transactions/savepoints/Substrait**: intentionally unsupported; these are
   compatibility stubs / no-op paths, not a planned SQL feature.
3. **Runtime server settings**: changing server settings through SQL is not
   supported; `mdp.settings` / `GetSettings` are intentionally read-only.

PG GUC compatibility (`SHOW`/`SET`, `DISCARD`, `DEALLOCATE`, command tags) is
intended to remain PostgreSQL-wire-only: these are tool compatibility shims,
not server business capabilities.
