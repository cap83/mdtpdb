# Airflow support

Type behavior for the new types: [Airflow](clients/airflow.md).

MDTPDB has an optional Airflow integration in
[`packages/mdtpdb-airflow`](../packages/mdtpdb-airflow/README.md). It is a
custom Airflow provider with a Flight connection type and a loading operator.
Data loading is done through Arrow Flight `do_put`, not through PostgreSQL
DML.

## Checked stack

- Python 3.12;
- Apache Airflow 3.4.1;
- `mdtpdb-client` 0.7.0;
- MDTPDB with the Flight listener (default port 8815; the test host uses
  58850).

## What is included

- Connection type `mdtpdb` and `MdtpdbFlightHook`;
- `MdtpdbFlightLoadOperator`, which reads a local Parquet, CSV or JSONL file
  and calls `MdtpFlightClient.put`;
- optional Flight stream compression (`lz4` or `zstd`);
- `append` and `overwrite` modes;
- an idempotent `request_id` derived from the Airflow DAG run, task, map
  index, source path and target table by default.

The hook uses the standard Airflow connection fields:

| Field | Meaning |
|---|---|
| host | Flight host |
| port | Flight port, for example `58850` |
| login / password | MDTPDB user credentials |
| schema | default database, for example `main` |
| Extra JSON `schema` | target schema, default `public` |
| Extra JSON `database` | optional database override |
| Extra JSON `tls` | use `grpc+tls` |
| Extra JSON `tls_root_certs` | path to a PEM CA file |

## Loading contract

- The source file must be accessible on the Airflow worker.
- The target database must exist. Flight ingestion does not execute
  `CREATE DATABASE`.
- The table is created automatically on the first Flight load.
- Flight supports `append` and `overwrite`; it does not support upsert/merge.
- A large file is read into one Arrow table in worker memory. Split very large
  inputs or use several tasks.
- The operator does not use PostgreSQL DML for loading. DML remains available
  for compatibility and point changes.

## Example and verification

The repository contains an example DAG and CSV in [`examples/airflow`](../examples/airflow/README.md).
The example uses `mode="overwrite"` and loads into `airflow_demo.public.orders`.

On the 4070 test host, the Airflow virtualenv is
`/home/anton/airflow-venv`, with `AIRFLOW_HOME=/home/anton/airflow` and DAGs in
`/home/anton/airflow-dags`. `psql` is not installed there; the
[example README](../examples/airflow/README.md) has the tested Python/psycopg
verification commands for that host.

Create the database:

```bash
PGPASSWORD='AdminTest2026!' psql -h 127.0.0.1 -p 55450 -U admin -d main \
  -c 'CREATE DATABASE airflow_demo'
```

Register the Flight connection:

```bash
/home/anton/airflow-venv/bin/airflow connections add mdtpdb_default \
  --conn-type mdtpdb \
  --conn-host 127.0.0.1 \
  --conn-port 58850 \
  --conn-login admin \
  --conn-password 'AdminTest2026!' \
  --conn-schema main \
  --conn-extra '{"schema":"public","tls":false}'
```

Run the DAG:

```bash
export AIRFLOW_HOME=/home/anton/airflow
export AIRFLOW__CORE__DAGS_FOLDER=/home/anton/airflow-dags
export AIRFLOW__CORE__LOAD_EXAMPLES=False
/home/anton/airflow-venv/bin/airflow dags test mdtpdb_flight_load 2026-01-01
```

Check the result:

```bash
PGPASSWORD='AdminTest2026!' psql -h 127.0.0.1 -p 55450 -U admin \
  -d airflow_demo -c 'SELECT * FROM public.orders ORDER BY id'
```

The expected rows are `(1, 'paid', 10.0)`, `(2, 'new', 20.0)` and
`(3, 'paid', 7.5)`. The load should not create a matching entry in
`mdp.dml_queue`.
