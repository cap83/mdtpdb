# DuckDB extensions

MDTPDB uses DuckDB 1.5.4 as its query engine. A few extensions are built into
DuckDB and always available:

- `core_functions`;
- `icu` — time zones, calendars and locale collations;
- `json`;
- `parquet`.

`httpfs` is handled separately by the `s3` configuration; see
[S3 external tables](s3.md).

## Locales are already available

`icu` is **statically linked and loaded** in every DuckDB build used by
MDTPDB. No extension installation is needed for locale-aware string collation
or time zones:

```sql
SELECT 'ё' < 'я' COLLATE ru;
SELECT * FROM events ORDER BY country COLLATE ru;
SELECT icu_sort_key('ё', 'ru');
```

`SET default_collation = 'ru'` sets the default collation for the current
session. It is session-local; use an explicit `COLLATE` when a query must not
depend on session state.

ICU does **not** make date or number formatting local. `strftime` month/day
names remain English, and SQL numeric literals and text casts always use a
decimal point. Format dates explicitly with `strftime`/`strptime` and format
numbers on the client if a locale-specific presentation is required.

## Administrator-controlled extensions

Users cannot run DuckDB `INSTALL` or `LOAD`. A server administrator maintains an
allowlist in `server.yaml`:

```yaml
duckdb_extensions:
  enabled: [excel, encodings, fts, avro]
  install: false          # true allows INSTALL at startup
  directory: ""           # empty = DuckDB's default extension directory
```

- `enabled` is both the allowlist and the list loaded into every new session.
- `install: true` lets the catalog service run `INSTALL` for those names at
  startup. It needs network access to DuckDB's official extension repository.
- `install: false` is the air-gapped/default mode: extension binaries must
  already be installed for the exact DuckDB 1.5.4 build and platform.
- `directory` points all processes at one shared DuckDB
  `extension_directory`. The catalog service creates it during installation;
  session workers require it to exist. When empty, DuckDB's user-level default
  directory is used.
- Configuration is read at startup only; restart the server after changing it.

The catalog service validates the configured extensions at startup. Each
session worker then loads the same list. A missing or incompatible binary
fails startup/login with an explicit error rather than silently continuing.

### Preinstalling in an offline image

Use the same DuckDB version and platform as the server to populate `directory`:

```python
import duckdb

connection = duckdb.connect()
connection.execute("SET extension_directory = '/opt/mdtpdb/extensions'")
for name in ("excel", "encodings", "fts", "avro"):
    connection.execute(f"INSTALL {name}")
```

Ship that directory with the image/package and keep it read-only. Set
`directory` to the same path in `server.yaml` and leave `install: false`.

### What loading does not unlock

Loading an extension makes its functions and types available to DuckDB.
MDTPDB's SQL rewrite still blocks direct file-reading functions such as
`read_xlsx`, `read_csv`, `read_avro`, `sqlite_scan`, `postgres_scan`,
`delta_scan` and `iceberg_scan`. Extension loading is therefore not a general
file-access bypass; server-side import/external-table policy must allow those
operations explicitly.

## Recommended extension set

The first practical set for a general analytical server is:

- `excel` — XLSX read/write and `excel_text` number formatting;
- `encodings` — CSV encodings beyond UTF-8, including Windows-1251;
- `fts` — full-text search indexes and functions;
- `avro` — Avro input files.

`spatial` and `inet` are useful, but they introduce extension types
(`GEOMETRY`, `INET`) that are outside the current MDTPDB type contract. Do not
enable them until those types are supported end to end.

Delta, Iceberg, DuckLake, Unity Catalog, PostgreSQL/MySQL/SQLite/ODBC scanners
and other network-backed extensions are intended for a later
administrator-controlled tier: they need credentials, network policy and
explicit source permissions. They should not be part of the default enabled
list.

## Safe SQL behavior

`INSTALL` and `LOAD` remain rejected in user SQL with `0A000`. `SET` and
`PRAGMA` attempts to change extension policy settings (`autoload_known_extensions`,
`autoinstall_known_extensions`, `extension_directory`, community/unsigned
extension flags and related repositories) are rejected by the SQL rewrite.
The `autoinstall_known_extensions` and `autoload_known_extensions` DuckDB
settings stay disabled in session workers.
