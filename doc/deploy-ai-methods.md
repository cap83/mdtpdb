# Deploying the ai-methods node on other LAN machines

This branch adds the Flight node API used by `aidsql`:

```text
Branch:  ai-methods
Base:    feature/partitioning
Commit:  ae024cd
Image:   cap83/mdtpdb:dev-ai-methods
```

The image is a **code image**. Catalog and parquet data are separate host/volume
state; do not put them in the image.

## 1. Get the image

On any machine with Docker Hub access:

```bash
docker pull cap83/mdtpdb:dev-ai-methods
# alias: cap83/mdtpdb:ai-methods points at the same image
```

Published digest:

```text
sha256:486a32f88a4c6ec9caba3cb73cbda86183fa438352fd6a0695aaec53d2f48ac0
```

If the image is not available in the registry, build it from source:

```bash
git clone https://github.com/cap83/mdtpdb.git
cd mdtpdb
git checkout ai-methods
docker build --network=host -t cap83/mdtpdb:dev-ai-methods .
```

The Docker build compiles the patched riffq fork in a builder stage and can take
20–40 minutes on a cold cache. Build on a machine that already has the Docker
Hub login (`192.168.0.195` in the current LAN) when publishing.

Alternative offline transfer:

```bash
# source machine
docker save cap83/mdtpdb:dev-ai-methods | gzip > mdtpdb-dev-ai-methods.tar.gz
scp mdtpdb-dev-ai-methods.tar.gz user@new-host:/tmp/
# target machine
gunzip -c /tmp/mdtpdb-dev-ai-methods.tar.gz | docker load
```

## 2. Run a node

Prepare directories and choose host ports unique on that machine:

```bash
sudo mkdir -p /srv/mdtpdb/data /srv/mdtpdb/parquet
```

```bash
docker run -d --name mdtpdb-ai --restart unless-stopped \
  --shm-size=1g \
  -p 55451:5432 \
  -p 58851:8815 \
  -p 59091:9090 \
  -e MDTPDB_USER=admin \
  -e MDTPDB_PASSWORD='change-me' \
  -e MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE=0 \
  -e MDTPDB_METRICS_HOST=0.0.0.0 \
  -e MDTPDB_DB_NAME=nyc \
  -e MDTPDB_DB_PATH=/app/data/nyc \
  -v /srv/mdtpdb/data:/app/data \
  -v /srv/mdtpdb/parquet:/data/parquet:ro \
  cap83/mdtpdb:dev-ai-methods
```

Notes:

- `55451`, `58851`, `59091` are **host** ports. Inside the container the
  services always listen on `5432` (PostgreSQL), `8815` (Flight), `9090`
  (metrics). Use whatever free ports the node should expose.
- On a fresh data volume, the bootstrap user is created once. On an existing
  catalog, `MDTPDB_USER`/`MDTPDB_PASSWORD` do **not** reset an existing user;
  use the credentials already in that catalog.
- `MDTPDB_DB_NAME`/`MDTPDB_DB_PATH` must be set **before first start** if the
  default database should be named `nyc` and live at `/app/data/nyc`.
- The default image config can be replaced explicitly:

```bash
-v /srv/mdtpdb/server.yaml:/app/config/server.yaml:ro
```

- If a custom config is used, keep its `default_db_name`/`default_db_path` and
  port values consistent with the volume/env settings.

Verify:

```bash
docker exec mdtpdb-ai python tools/smoke_test.py \
  grpc://127.0.0.1:8815 admin 'change-me'
```

And from a machine with psycopg/psql:

```bash
psql 'postgresql://admin:change-me@NEW_HOST:55451/nyc?sslmode=disable' \
  -c 'select mdp_version(), current_database()'
```

## 3. Data: fresh node, external folder, or full clone

### A. Empty node

Just pull the image and start it. Use Flight `materialize` / `do_put` to create
tables. This is the safest way to test planner code without copying data.

### B. External parquet folder

Mount the dataset read-only at the same path inside the container as the
catalog expects, create the database/schema, then register the folder:

```sql
CREATE DATABASE nyc;
CREATE SCHEMA fhv;
```

```text
Flight action register_folder:
  {"database":"nyc","schema":"fhv","table":"trips",
   "location":"/data/parquet/fhv","tags":["external"]}
```

`register_folder` infers parquet columns. The folder must be visible inside
the container at exactly the path stored in the catalog.

### C. Full clone of the 4070 data

The 4070 node stores the catalog and managed partitioning data in
`/home/anton/mdtpdb-data` (container path `/app/data`), and the read-only FHV
dataset in `/home/anton/mdtpdb-parquet` (container path `/data/parquet`).

For a **consistent** copy, stop the source server or copy from a filesystem
snapshot; then rsync both directories to the target host and mount them at the
same container paths:

```bash
rsync -a --delete SOURCE:/home/anton/mdtpdb-data/ /srv/mdtpdb/data/
rsync -a --delete SOURCE:/home/anton/mdtpdb-parquet/ /srv/mdtpdb/parquet/
```

External table locations are absolute paths such as `/data/parquet/fhv`; the
target mount must expose the same path. Managed table locations are relative
under `/app/data` (`data/nyc/fhv/...`), so copying the whole volume preserves
them.

Do not copy a live catalog file while it is being written; use a snapshot or
stopped copy.

### D. Copy a table over Flight (`copy_table`)

No coordinator memory is used; the target node streams from the source:

```text
Flight action copy_table:
{
  "source_uri": "grpc://192.168.0.147:58850",
  "source_user": "admin",
  "source_password": "<source admin password>",
  "source_database": "nyc",
  "source_schema": "fhv",
  "source_table": "trips",
  "target_database": "nyc",
  "target_schema": "fhv",
  "target_table": "trips_copy",
  "mode": "create"
}
```

- `source_database` selects the source session database; `source_uri` points
  at the source node's **Flight** port, not PostgreSQL.
- `mode=create` requires the target table not to exist; `append` requires an
  existing table; `overwrite` replaces the target parquet manifest.
- For a partitioned source, first create the target table with the same
  `PARTITION BY`/partitions, then use `mode=append`. `copy_table` copies rows,
  not partition DDL/metadata. Copying into an unpartitioned target flattens
  the data.
- The target must be able to reach the source Flight port; firewall rules
  must allow it. Source credentials must be supplied in the request.

## 4. Node API smoke from another machine

Install the package from the branch (or use the repo virtualenv), then:

```python
from mdtpdb.protocols.flight_client import MdtpFlightClient

c = MdtpFlightClient("grpc://192.168.0.147:58850")
c.login(user="admin", password="...", database="nyc", schema="fhv")
print(c.health()["node"])
print(c.list_tables(database="nyc", schema="fhv"))
print(c.table_parts("nyc", "fhv", "trips_partitioned", limit=3))
print(c.execute_fragment(
    "select count(*) as n from fhv.trips_partitioned "
    "where pickup_datetime >= TIMESTAMP '2019-01-01' "
    "and pickup_datetime < TIMESTAMP '2019-02-01'"
))
c.logout()
```

## 5. Current 4070 test node

```text
Host:      192.168.0.147
Container: mdtpdb-async-dml-test
Image:     cap83/mdtpdb:dev-ai-methods
PG port:   55450   (container 5432)
Flight:    58850   (container 8815)
Metrics:   59090   (container 9090)
Database:  nyc
Table:     fhv.trips_partitioned (93 monthly partitions, 165,597,631 rows)
Source:    fhv.trips (external, unchanged)
```

The current 4070 container is directly reachable on these ports. For a new
node, use distinct host ports and ensure Flight (not only PostgreSQL) is
reachable by the coordinator/peer nodes.

## 6. Firewall and network notes

- PG wire is for clients/psql/DBeaver; Flight is for data transfer, node API,
  catalog actions and `copy_table`.
- On Linux hosts check `ufw`/`nftables` or the cloud security group for the
  chosen Flight/PG ports.
- If nodes run in the same Docker network, use container names and internal
  ports (`grpc://<service>:8815`) instead of host ports.
- TLS: current LAN nodes use `grpc://` with TLS disabled. For `grpc+tls://`,
  mount the cert/key config and use the TLS CA; do not silently switch the URI
  scheme.
