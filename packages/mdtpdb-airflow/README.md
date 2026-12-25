# mdtpdb-airflow

Type behavior for the new types: [Airflow](../../doc/clients/airflow.md).

Apache Airflow integration for MDTPDB.

The package provides:

- `MdtpdbFlightHook` with the Airflow connection type `mdtpdb`;
- `MdtpdbFlightLoadOperator`, which loads Parquet, CSV or JSONL through the
  MDTPDB Arrow Flight `do_put` API.

Loading deliberately does **not** use PostgreSQL DML. The operator sends Arrow
data over Flight and MDTPDB writes the parquet part and catalog update itself.

## Install

```bash
python -m pip install "apache-airflow==3.4.1" "mdtpdb-client>=0.7.0"
python -m pip install ./packages/mdtpdb-airflow
```

## Connection

Create an Airflow connection of type `mdtpdb`:

- Host: Flight host;
- Port: Flight port (for example `58850`);
- Login / Password: MDTPDB user credentials;
- Schema: default database (for example `main`);
- Extra:

```json
{
  "schema": "public",
  "database": "main",
  "tls": false
}
```

`database` overrides the database selected by the connection's `schema` field.
The target schema is `extra.schema` (default `public`). For TLS set `tls` to
`true` and optionally point `tls_root_certs` at a PEM CA file.

## Example DAG

```python
from datetime import datetime

from airflow.sdk import DAG
from mdtpdb_airflow.operators.mdtpdb import MdtpdbFlightLoadOperator

with DAG(
    dag_id="mdtpdb_flight_load",
    schedule=None,
    start_date=datetime(2026, 1, 1),
    catchup=False,
) as dag:
    MdtpdbFlightLoadOperator(
        task_id="load_orders",
        mdtpdb_conn_id="mdtpdb_default",
        source_path="/home/anton/airflow-data/orders.csv",
        table="orders",
        database="airflow_demo",
        mode="append",
    )
```

The source file must be readable by the Airflow worker. The database must
already exist; Flight ingestion does not execute `CREATE DATABASE`. Tables are
created automatically on the first `do_put`.

## Idempotency

By default the operator derives a stable MDTPDB `request_id` from the Airflow
DAG run, task, map index, source path and target table. A retry of the same
task therefore does not duplicate an already-applied Flight load. Set
`request_id` explicitly to control the key, or `idempotent=False` to omit it.

## Limits

- Flight ingestion supports `append` and `overwrite`; it does not provide
  upsert/merge semantics.
- The operator reads one Arrow table into worker memory. For very large files,
  pre-split the data or run several tasks.
- PostgreSQL DML remains available for compatibility, but it is not the normal
  loading path.
