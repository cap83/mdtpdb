# Airflow example for MDTPDB

This example shows the supported Airflow path for data loading: a DAG task
uses `MdtpdbFlightLoadOperator`, which sends a local CSV to MDTPDB through the
Arrow Flight `do_put` API. It does not insert data through PostgreSQL DML.

Files:

- [`dags/mdtpdb_flight_load.py`](dags/mdtpdb_flight_load.py) — example DAG;
- [`data/orders.csv`](data/orders.csv) — sample input.

The operator and hook live in [`packages/mdtpdb-airflow`](../../packages/mdtpdb-airflow/README.md).

## Local setup on the 4070 test host

The test environment is a Python 3.12 virtualenv with Airflow 3.4.1:

```bash
AIRFLOW_HOME=/home/anton/airflow
AIRFLOW_DAGS=/home/anton/airflow-dags
AIRFLOW_PY=/home/anton/airflow-venv/bin/python
AIRFLOW_BIN=/home/anton/airflow-venv/bin

export AIRFLOW_HOME AIRFLOW_DAGS
export AIRFLOW__CORE__DAGS_FOLDER="$AIRFLOW_DAGS"
export AIRFLOW__CORE__LOAD_EXAMPLES=False
```

The package is installed editable into the Airflow virtualenv. The database
`airflow_demo` must exist before the DAG runs. On the test host `psql` is not
installed, so use the Airflow venv's `psycopg` (installed for verification):

```bash
/home/anton/airflow-venv/bin/python - <<'PY'
import psycopg

with psycopg.connect(
    "postgresql://admin:AdminTest2026!@127.0.0.1:55450/main?sslmode=disable",
    autocommit=True,
) as conn:
    conn.execute("CREATE DATABASE airflow_demo")
PY
```

Connection registration:

```bash
"$AIRFLOW_BIN/airflow" connections add mdtpdb_default \
  --conn-type mdtpdb \
  --conn-host 127.0.0.1 \
  --conn-port 58850 \
  --conn-login admin \
  --conn-password 'AdminTest2026!' \
  --conn-schema main \
  --conn-extra '{"schema":"public","tls":false}'
```

The DAG reads `/home/anton/airflow-data/orders.csv` by default. Copy the sample
there, or set `MDTPDB_AIRFLOW_SOURCE_PATH` before starting Airflow:

```bash
mkdir -p /home/anton/airflow-data
cp data/orders.csv /home/anton/airflow-data/orders.csv
```

## Manual verification

```bash
"$AIRFLOW_BIN/airflow" db migrate
"$AIRFLOW_BIN/airflow" dags list | grep mdtpdb
"$AIRFLOW_BIN/airflow" dags test mdtpdb_flight_load 2026-01-01
```

The DAG task must finish successfully. Check the result in MDTPDB and confirm
that the load did not pass through the DML queue:

```bash
/home/anton/airflow-venv/bin/python - <<'PY'
import psycopg

with psycopg.connect(
    "postgresql://admin:AdminTest2026!@127.0.0.1:55450/airflow_demo?sslmode=disable",
    autocommit=True,
) as conn:
    print(
        conn.execute(
            "SELECT id, status, amount FROM public.orders ORDER BY id"
        ).fetchall()
    )

with psycopg.connect(
    "postgresql://admin:AdminTest2026!@127.0.0.1:55450/main?sslmode=disable",
    autocommit=True,
) as conn:
    print(
        conn.execute(
            "SELECT count(*) FROM mdp.dml_queue WHERE table_name = 'orders'"
        ).fetchone()
    )
PY
```

Expected result:

```text
[(1, 'paid', 10.0), (2, 'new', 20.0), (3, 'paid', 7.5)]
(0,)
```

The table was created and populated by Flight ingestion, not by permanent
DML.

The example uses `mode="overwrite"`, so rerunning the DAG replaces the table
contents. Change `mode` to `append` to test incremental ingestion.
