# mdtpdb-client

Type behavior for the new types: [Python client](../../doc/clients/python-client.md).

Lightweight Python client for the MDTPDB Arrow Flight API.

It contains only the Flight client and its protocol dependencies (`pyarrow`,
`protobuf`); it does not install the MDTPDB server (`duckdb`, `riffq`, etc.).

## Install

```bash
pip install mdtpdb-client
```

For `MdtpFlightClient.execute()` (pandas result):

```bash
pip install "mdtpdb-client[pandas]"
```

The standalone client is released in lockstep with the MDTPDB server:
`mdtpdb-client X.Y.Z` is published for server `X.Y.Z`, even when the client code
has not changed. The server package pins `mdtpdb-client==X.Y.Z`. Optional
integration packages under `packages/` keep their own versions.

## Usage

```python
import pyarrow as pa
from mdtpdb_client import MdtpFlightClient

with MdtpFlightClient("grpc://127.0.0.1:8815") as client:
    # health does not require a session
    print(client.health())

    client.login(user="admin", password="secret", database="demo")
    assert client.is_authenticated

    table = pa.table({"id": [1, 2, 3], "name": ["a", "b", "c"]})
    # database defaults to the login database
    print(client.put(table, "events", mode="append"))

    # Materialize as Arrow
    result = client.query("select count(*) from events")
    print(result)

    # Stream Arrow batches
    for batch in client.query_reader("select * from events"):
        print(batch.num_rows)

    # pandas optional extra
    print(client.execute("select 1 as answer"))
```

The context manager calls `logout()`/`close()` automatically. `session_id`,
`is_authenticated`, `user`, `database` and `schema` expose the current session
state.

## Typed MDTP Flight API

The typed `mdtpdb.flight` commands are available through `client.typed`:

```python
from mdtpdb_client import MdtpFlightClient

with MdtpFlightClient("grpc://127.0.0.1:8815") as client:
    client.login(user="admin", password="secret", database="demo")

    info = client.typed.get_server_info()
    print(info["api_version"], info["api_major"], info["supported_api_versions"])

    views = client.typed.list_system_views()
    resources = client.typed.get_session_resources()
    client.typed.set_session_resources(threads=2)
    print(client.typed.get_session_resources())

    result = client.typed.create_user("alice", "Password1!", superuser=False)
    print(result.message, result.affected)
    user = client.typed.get_user("alice")
    client.typed.set_password("alice", "Password2!")
    client.typed.drop_user("alice")
```

The full convenience surface includes:

- `get_server_info`, `list_system_views`, `get_session_resources`,
  `set_session_resources`, `get_compatibility_info`;
- `list_users`, `get_user`, `create_user`, `drop_user`, `set_password`;
- `list_roles`, `get_role`, `create_role`, `drop_role`, `grant_role`,
  `revoke_role`, `alter_default_privileges`;
- `get_settings`;
- `backup_metadata`, `import_duckdb`, `reset_dml_wal`, `cancel_query`,
  `kill_session`, `compact`.

For raw typed requests and results use `client.typed.read(request)` and
`client.typed.command(request)` with the generated messages:

```python
from mdtpdb_client import MdtpFlight_pb2 as api

table = client.typed.read(api.ListUsersRequest())
result = client.typed.command(api.CompactRequest(force=True))
```

The package exports `MdtpFlight_pb2` and `TypedFlightApi`. Protobuf message
definitions are kept in `proto/MdtpFlight.proto` in the MDTPDB repository.

### Compressed uploads

`put()` accepts `compression="lz4"` or `"zstd"` to compress uploaded Arrow
record batch buffers:

```python
events = pa.table({"id": [1, 2, 3], "name": ["a", "b", "c"]})

with MdtpFlightClient("grpc://127.0.0.1:8815") as client:
    client.login(user="admin", password="secret", database="demo")
    client.put(events, "events", mode="append", compression="zstd")
```

Compression applies to the client-to-server `put` stream. Query result
batches are still sent uncompressed by the server.

### Idempotent uploads

Pass a stable `request_id` to make a retry safe for `put()`:

```python
with MdtpFlightClient("grpc://127.0.0.1:8815") as client:
    client.login(user="admin", password="secret", database="demo")
    client.put(
        events,
        "events",
        mode="append",
        compression="zstd",
        request_id="daily-load-2026-12-19",
    )
```

A retry with the same `request_id` returns the recorded result instead of
appending the rows again. Reuse a request id only for the same logical upload.
Without `request_id`, Flight append remains at-least-once on retries.

For TLS use `grpc+tls://...` and pass `tls_root_certs`:

```python
from pathlib import Path

client = MdtpFlightClient(
    "grpc+tls://db.example.com:8815",
    tls_root_certs=Path("ca.crt").read_bytes(),
)
```

The database must already exist; create it through the PostgreSQL port
(`CREATE DATABASE ...`) before uploading over Flight.

## Publishing

The package is built and published by
`.github/workflows/publish-client.yml` on server `v*` tags. The workflow checks
that the tag, server version, client version and server dependency pin all
match before publishing. Configure a PyPI Trusted Publisher for the
`mdtpdb-client` project with environment `pypi`. A separate `client-v*` tag is
not required.

## Links

- [MDTPDB repository](https://github.com/cap83/mdtpdb)
- [Typed MDTP Flight API](https://github.com/cap83/mdtpdb/blob/main/doc/flight-api.md)
- [Arrow Flight SQL](https://github.com/cap83/mdtpdb/blob/main/doc/flight-sql.md)
- [Data loading guide](https://github.com/cap83/mdtpdb/blob/main/doc/data-loading.md)
- [User guide](https://github.com/cap83/mdtpdb/blob/main/doc/user-guide.md)


## License

MDTPDB client is licensed under the **Apache License 2.0**. See
[LICENSE](LICENSE), [NOTICE](NOTICE), [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
and the third-party license texts in [`licenses/`](licenses/).
