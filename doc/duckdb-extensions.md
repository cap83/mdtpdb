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

## Internet access and offline installation

`LOAD` never needs network access. Network access is needed only when the
server has to run `INSTALL`: either because `install: true`, or because the
extension binary is not present in the extension directory. For an offline or
air-gapped server, set `install: false` and preinstall the `.duckdb_extension`
binaries.

MDTPDB 0.7.4 uses **DuckDB 1.5.4**. The official MDTPDB packages target
`linux_amd64` (Docker and Linux tar) and `windows_amd64` (Windows installers and
portable zip). DuckDB expects this layout under `duckdb_extensions.directory`:

```text
/opt/mdtpdb/extensions/
└── v1.5.4/
    ├── linux_amd64/
    │   ├── excel.duckdb_extension
    │   └── fts.duckdb_extension
    └── windows_amd64/
        ├── excel.duckdb_extension
        └── fts.duckdb_extension
```

Official extension files are served as gzip-compressed binaries:

```text
https://extensions.duckdb.org/v1.5.4/<platform>/<name>.duckdb_extension.gz
```

Decompress each file and remove the `.gz` suffix; the `.duckdb_extension.info`
sidecar is not required for an explicit `LOAD`. Keep the directory readable by
the service account and preferably read-only.

### Download on an internet-connected Linux host

Prepare the directory for the target Linux server (not necessarily for the
machine running the download, as long as it has the same platform):

```bash
VERSION=1.5.4
PLATFORM=linux_amd64
DEST=/opt/mdtpdb/extensions/v1.5.4/$PLATFORM

mkdir -p "$DEST"
for name in excel encodings fts avro; do
  curl -fLo "$DEST/$name.duckdb_extension.gz" \
    "https://extensions.duckdb.org/$VERSION/$PLATFORM/$name.duckdb_extension.gz"
  gzip -f -d "$DEST/$name.duckdb_extension.gz"
done
```

### Download on Windows

For a `windows_amd64` target, run in PowerShell. `Invoke-WebRequest` downloads
the gzip; .NET decompresses it directly:

```powershell
$Version  = '1.5.4'
$Platform = 'windows_amd64'
$Dest     = "C:\ProgramData\MDTPDB\extensions\$Version\$Platform"
New-Item -ItemType Directory -Force $Dest | Out-Null

foreach ($Name in 'excel', 'encodings', 'fts', 'avro') {
    $Gz  = Join-Path $Dest "$Name.duckdb_extension.gz"
    $Out = Join-Path $Dest "$Name.duckdb_extension"
    Invoke-WebRequest `
        "https://extensions.duckdb.org/$Version/$Platform/$Name.duckdb_extension.gz" `
        -OutFile $Gz
    $input = [IO.File]::OpenRead($Gz)
    $output = [IO.File]::Create($Out)
    $gzip = [IO.Compression.GZipStream]::new(
        $input, [IO.Compression.CompressionMode]::Decompress)
    $gzip.CopyTo($output)
    $gzip.Dispose(); $output.Dispose(); $input.Dispose()
    Remove-Item $Gz
}
```

### Alternative: download with a matching DuckDB

If you already have DuckDB 1.5.4 for the **target platform** on an
internet-connected host, let DuckDB populate the same directory layout:

```python
import duckdb

connection = duckdb.connect()
connection.execute("SET extension_directory = '/opt/mdtpdb/extensions'")
for name in ("excel", "encodings", "fts", "avro"):
    connection.execute(f"INSTALL {name}")
```

This is only an offline-preparation step; copy the resulting directory to the
server and do not enable `install` there.

### Enable the offline server

```yaml
duckdb_extensions:
  enabled: [excel, encodings, fts, avro]
  install: false
  directory: /opt/mdtpdb/extensions
```

On Windows use an absolute path such as
`C:\ProgramData\MDTPDB\extensions`. For Docker, mount the directory read-only
into the container and point `directory` at the mount path. Restart MDTPDB:
the catalog service validates the binaries with `LOAD`; a missing or
incompatible file stops startup with an explicit error. No internet is needed
on the server. Verify from a session:

```sql
SELECT extension_name, loaded, installed
FROM duckdb_extensions()
WHERE extension_name = 'excel';

SELECT excel_text(1234.5, '#,##0.00');
```

### S3/httpfs in an offline image

`httpfs` is managed by the `s3` section rather than by
`duckdb_extensions.enabled`. To read S3 offline, download
`httpfs.duckdb_extension` for the same DuckDB version/platform into the same
extension directory, set `duckdb_extensions.directory` to that directory, and
set `s3.install_extension: false`. The catalog and session workers then use the
preinstalled `httpfs` binary without network installation.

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

`spatial` is useful and its `GEOMETRY` type is covered by the current MDTPDB
type contract when the runtime provides it; Flight returns geoarrow `.wkb`,
and PostgreSQL exposes the generic text type `mdp.geometry`. The `inet`
extension introduces `INET`, which remains outside the current type contract;
do not enable it until that type is supported end to end.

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
