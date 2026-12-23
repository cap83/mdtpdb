# Node table-file API (internal, ansodp)

This is a deliberately separate, internal node-level API for ansodp. It is not
part of the public `mdtpdb.flight` control API and is intentionally not linked
from the documentation index or changelog.

The unit of transfer is one parquet file of a table. A table part can be
listed, exported as Arrow rows, imported into another table, or sampled for
value distributions.

## Methods

All messages live in the existing `mdtpdb.flight` protobuf package and use the
`Node` prefix so they stay separate from the public typed control API.

| Method | Transport | Result |
|---|---|---|
| `NodeListTableFilesRequest` | Typed read (`FlightDescriptor.command` + `Any`) | Arrow table with one row per parquet file |
| `NodeGetTableStatsRequest` | Typed read | Arrow table with one row per column |
| `NodeExportTableFileRequest` | Typed read | Arrow table with the part's rows |
| `NodeImportTableFileRequest` | Typed `DoPut` descriptor; Arrow table in the stream | `Any(CommandResult)` with `NodeImportTableFileResult` detail |

### `NodeListTableFilesRequest`

Fields: `database`, `schema`, `table`, optional `partition`.

Each result row contains:

- `database`, `schema`, `table`;
- `partition` (null for unpartitioned tables);
- `file` — relative path inside the table folder, suitable for export/stats;
- `path` — absolute path on the node;
- `size_bytes`, `rows`, `row_groups`;
- `exists`.

For partition metadata, use `mdp.table_partitions` through SQL. This method
lists the actual parquet files that are part of the table manifest.

External/Hive and S3 tables are not supported by this internal file API yet;
managed local and registered local-folder tables are.

### `NodeGetTableStatsRequest`

Fields:

- `database`, `schema`, `table` — required/current-session defaults;
- `file` — optional relative file name from `NodeListTableFiles`; empty means
  the whole table;
- `columns` — optional column subset;
- `sample_rows` — optional; absent means 100000, `0` means a full scan;
- `top_k` — optional; absent or `0` means 10 most frequent values per column.

Each result row contains:

- `database`, `schema`, `table`, `file` (null for whole-table stats);
- `column`, `data_type`;
- `rows`, `sampled_rows`, `null_count`, `distinct_count`;
- `top_values` — JSON list `[{"value": "...", "count": N}, ...]`;
- `full` — whether all rows were scanned.

The result is diagnostic and is not persisted in the catalog. `distinct_count`
and `top_values` describe the sampled rows unless `full=true`.

### `NodeExportTableFileRequest`

Fields: `database`, `schema`, `table`, `file`.

Returns an Arrow table containing the rows of exactly that parquet file. The
schema is the table's data schema. This is a row-level export; the target
import writes a new parquet file and does not preserve source file bytes or
row-group boundaries.

### `NodeImportTableFileRequest`

Fields: `database`, `schema`, `table`, `mode` (`append` default, or
`overwrite`), optional `request_id`.

The request is sent in the `FlightDescriptor.command` of `DoPut`; the Arrow
table body carries the rows. Existing Flight ingestion semantics apply:

- a missing target table is created if the caller has `CREATE`;
- an existing target table requires `INSERT`;
- `overwrite` replaces the table manifest with the imported part;
- partitioned targets use the normal partition routing of ingestion.

The `DoPut` reply is an `Any`-wrapped `CommandResult`; its `detail` is
`NodeImportTableFileResult` with `database`, `schema`, `table`, `file`, `rows`,
and `bytes`.

## Python client

```python
from mdtpdb_client import MdtpFlightClient

with MdtpFlightClient("grpc://127.0.0.1:8815") as client:
    client.login(user="admin", password="secret", database="main")

    files = client.typed.node_list_table_files(
        "events", schema="public"
    )
    file_name = files["file"][0].as_py()

    part = client.typed.node_export_table_file(
        "events", file_name, schema="public"
    )
    stats = client.typed.node_get_table_stats(
        "events", schema="public", file=file_name
    )

    result = client.typed.node_import_table_file(
        part,
        "events_copy",
        database="main",
        schema="public",
        mode="overwrite",
    )
    print(result["rows"])
```

`NodeListTableFiles`, `NodeGetTableStats`, and `NodeExportTableFile` require
`SELECT` on the table. `NodeImportTableFile` uses the existing ingestion
permission checks (`CREATE` for a new table, `INSERT` for an existing one).

Reads can also be sent directly through `client.typed.read(request)` / raw
Flight; the generated protobuf messages are exported as
`mdtpdb_client.MdtpFlight_pb2`.
